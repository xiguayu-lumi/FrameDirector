/* FrameDirector 观众端 · live.js
 * 零构建原生 ES2020。拉取 /api/live，SSE 新图顶入，灯箱下载/分享，kiosk 轮播。
 */
(() => {
  'use strict';

  const state = {
    photos: [],
    byId: new Map(),
    groups: [],
    event: null,
    stream: null,
    lastEventId: 0,
    seen: new Set(),
    pendingNew: 0,
    lightboxIndex: -1,
    restoreFocus: null,
    kiosk: false,
    kioskTimer: null,
    kioskIndex: 0,
    io: null,
  };

  const $ = (id) => document.getElementById(id);
  const gallery = $('gallery');
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const pad = (n) => String(n).padStart(2, '0');
  const timeText = (iso) => {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(11, 16);
    return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  const dateText = (iso) => {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
    return `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日`;
  };
  /* 后端 /media/* 路由未就绪时，把本地绝对路径按已知目录安全映射为 /media URL；已是 URL 则原样返回。 */
  function mediaSrc(value) {
    if (!value) return null;
    const text = String(value);
    if (/^(https?:)?\/\//i.test(text) || text.startsWith('/') || text.startsWith('data:')) return text;
    const normalized = text.replace(/\\/g, '/');
    const lower = normalized.toLowerCase();
    for (const [marker, prefix] of [['/data/photos/', '/media/photos/'], ['/incoming_photos/', '/media/incoming/']]) {
      const index = lower.lastIndexOf(marker);
      if (index >= 0) return prefix + encodeURI(normalized.slice(index + marker.length)).replace(/#/g, '%23').replace(/\?/g, '%3F');
    }
    return null;
  }

  const kioskWanted = (() => {
    if (location.pathname.replace(/\/$/, '') === '/live/kiosk') return true;
    try { return new URLSearchParams(location.search).get('kiosk') === '1'; } catch (_) { return false; }
  })();

  async function fetchJson(url) {
    const response = await fetch(url, { cache: 'no-store' });
    if (!response.ok) throw new Error(`请求失败（HTTP ${response.status}）`);
    return response.json();
  }

  /* ------------------------------------------------------------------ */
  /* 载入 /api/live                                                       */
  /* ------------------------------------------------------------------ */
  async function loadLive() {
    const data = await fetchJson('/api/live');
    state.event = data;
    state.byId.clear();
    state.photos = [];
    const items = [];
    const groups = Array.isArray(data.by_stage) ? data.by_stage : (Array.isArray(data.stage_groups) ? data.stage_groups : (Array.isArray(data.stages) ? data.stages : []));
    const stageMeta = new Map((Array.isArray(data.stages) ? data.stages : []).map((s) => [String(s.stage_id), s]));
    for (const group of groups) {
      const list = Array.isArray(group.items) ? group.items : [];
      const meta = stageMeta.get(String(group.stage_id)) || {};
      for (const item of list) {
        if (!item || !item.image_url) continue;
        const photo = {
          id: item.photo_id,
          stageId: item.stage_id,
          stageName: item.stage_name || group.stage_name || '未归属',
          stageStart: group.start || meta.start || null,
          stageEnd: group.end || meta.end || null,
          url: mediaSrc(item.image_url), thumb: mediaSrc(item.thumbnail_url || item.image_url),
          width: item.width || null,
          height: item.height || null,
          capturedAt: item.captured_at || null,
          publishedAt: item.published_at || null,
          caption: item.caption || '',
        };
        if (state.byId.has(photo.id)) continue;
        state.byId.set(photo.id, photo);
        items.push(photo);
      }
    }
    state.photos = items;
    // 多个无法映射到当前阶段名的旧 stage_id 一律按展示名「未归属」合并为唯一一组，
    // 严禁导航栏并排出现多个「未归属 17 / 未归属 07 / 未归属 01」。
    const grouped = new Map();
    for (const group of groups) {
      const isUnassigned = !group.stage_name?.trim() || group.stage_name.trim() === '未归属';
      const key = isUnassigned ? '__unassigned__' : group.stage_name;
      if (!grouped.has(key)) {
        grouped.set(key, {
          id: isUnassigned ? 'unassigned' : (group.stage_id ?? group.stage_name),
          name: isUnassigned ? '未归属' : group.stage_name,
          start: group.start || null,
          end: group.end || null,
          items: [],
        });
      }
      const bucket = grouped.get(key);
      for (const entry of (group.items || [])) {
        if (entry && entry.image_url && !bucket.items.includes(entry.photo_id)) bucket.items.push(entry.photo_id);
      }
    }
    state.groups = [...grouped.values()].filter((group) => group.items.length);
    render();
  }

  /* ------------------------------------------------------------------ */
  /* 渲染                                                                 */
  /* ------------------------------------------------------------------ */
  function render() {
    const name = state.event && state.event.event_name;
    $('liveTitle').textContent = name || '实时画廊';
    const eventDate = state.event && (state.event.event_date || state.event.date);
    const total = state.photos.length;
    $('liveMeta').innerHTML = [eventDate ? esc(dateText(eventDate)) : null, total ? `${total} 张已发布` : null].filter(Boolean).join('<br>') || '等待活动信息';
    document.title = name ? `${name} · 实时画廊` : '帧导 · 实时画廊';
    if (state.kiosk) {
      $('kioskTitle').textContent = name || '';
      $('galleryMain').hidden=true;
      $('masthead').hidden=true;
      startKiosk();
      return;
    }

    const hasPhotos = total > 0;
    $('standby').hidden = hasPhotos || state.kiosk;
    $('cover').hidden = !hasPhotos;
    $('stageNav').hidden = !hasPhotos || state.groups.length < 2;
    $('colophon').hidden = !hasPhotos;

    if (hasPhotos) {
      const cover = state.photos[0];
      const img = $('coverImage');
      if (img.dataset.src !== cover.thumb) {
        img.dataset.src = cover.thumb;
        img.classList.remove('ready');
        img.alt = cover.caption || '精选照片';
        img.src = cover.thumb;
        const done = () => img.classList.add('ready');
        if (img.decode) img.decode().then(done).catch(done); else img.onload = done;
        $('coverCaptionMeta').textContent = `${cover.stageName} · ${timeText(cover.publishedAt || cover.capturedAt)}`;
      }
      renderStageNav();
      renderGallery();
      $('colophonText').textContent = `${name || '本场活动'} · 共 ${total} 张 · 由帧导 实时发布`;
    } else {
      gallery.innerHTML = '';
    }
    if (state.kiosk) startKiosk(); else stopKiosk();
  }

  function renderStageNav() {
    const nav = $('stageNav');
    nav.innerHTML = `<div class="stage-nav-inner">${state.groups.map((group) => `<a class="stage-link" href="#stage-${esc(group.id)}">${esc(group.name)}<span class="mono">${pad(group.items.length)}</span></a>`).join('')}</div>`;
  }

  function renderGallery() {
    const fragment = document.createDocumentFragment();
    for (const group of state.groups) {
      const section = document.createElement('section');
      section.className = 'stage-section';
      section.id = `stage-${group.id}`;
      const range = group.start && group.end ? `${group.start} – ${group.end}` : (group.start || '');
      section.innerHTML = `<header class="stage-head"><h2>${esc(group.name)}</h2><div class="stage-sub">${range ? `${esc(range)}<br>` : ''}${group.items.length} 张</div></header>`;
      const grid = document.createElement('div');
      grid.className = 'masonry';
      group.items.forEach((id, index) => {
        const photo = state.byId.get(id);
        if (!photo) return;
        grid.appendChild(buildPhoto(photo, index === 0));
      });
      section.appendChild(grid);
      fragment.appendChild(section);
    }
    gallery.replaceChildren(fragment);
    observeReveals();
  }

  function buildPhoto(photo, isFirst) {
    const node = document.createElement('figure');
    node.className = `photo${isFirst ? ' first' : ''}${photo.fresh ? ' new-flash' : ''}`;
    node.dataset.id = photo.id;
    const ratio = photo.width && photo.height ? `${photo.width} / ${photo.height}` : '4 / 3';
    node.innerHTML = `
      <div class="photo-frame" style="aspect-ratio:${ratio}">
        <img alt="${esc(photo.caption || photo.stageName)}" decoding="async" loading="${isFirst ? 'eager' : 'lazy'}" src="${esc(photo.thumb)}">
      </div>
      <figcaption class="photo-caption"><span class="cap">${esc(photo.caption || photo.stageName)}</span><span class="time">${esc(timeText(photo.publishedAt || photo.capturedAt))}</span></figcaption>`;
    const img = node.querySelector('img');
    const ready = () => img.classList.add('ready');
    if (img.decode) img.decode().then(ready).catch(ready); else img.onload = ready;
    img.onerror = () => { node.querySelector('.photo-frame').style.background = 'rgba(37,35,30,.08)'; ready(); };
    node.addEventListener('click', () => openLightbox(state.photos.findIndex((p) => p.id === photo.id), node));
    return node;
  }

  function observeReveals() {
    if (state.io) state.io.disconnect();
    const nodes = gallery.querySelectorAll('.photo:not(.seen)');
    if (!('IntersectionObserver' in window)) { nodes.forEach((n) => n.classList.add('seen')); return; }
    state.io = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) { entry.target.classList.add('seen'); state.io.unobserve(entry.target); }
      }
    }, { rootMargin: '0px 0px 120px 0px', threshold: 0.05 });
    nodes.forEach((n, i) => { n.style.transitionDelay = `${Math.min(i, 6) * 35}ms`; state.io.observe(n); });
    /* 兜底：视口高度异常（如嵌入预览为 0）时观察器不会回调，延迟后直接显示。 */
    setTimeout(() => {
      if (window.innerHeight === 0) nodes.forEach((n) => n.classList.add('seen'));
    }, 700);
  }

  /* ------------------------------------------------------------------ */
  /* SSE 新图顶入                                                         */
  /* ------------------------------------------------------------------ */
  function connectStream() {
    if (state.stream) state.stream.close();
    if (!('EventSource' in window)) return;
    const url = state.lastEventId ? `/api/events/stream?after_id=${state.lastEventId}` : '/api/events/stream';
    const source = new EventSource(url);
    state.stream = source;
    const bump = (event) => {
      try { const data = JSON.parse(event.data); if (data.event_id) state.lastEventId = Math.max(state.lastEventId, Number(data.event_id)); } catch (_) { /* ignore */ }
    };
    source.addEventListener('photo.state_changed', (event) => {
      bump(event);
      let data = {};
      try { data = JSON.parse(event.data); } catch (_) { return; }
      if (data.to_state === 'PUBLISHED') scheduleReload();
    });
    source.onmessage = bump;
  }

  let reloadTimer = null;
  function scheduleReload() {
    clearTimeout(reloadTimer);
    reloadTimer = setTimeout(async () => {
      const before = new Set(state.photos.map((p) => p.id));
      try {
        await loadLive();
        const fresh = state.photos.filter((p) => !before.has(p.id));
        if (fresh.length) {
          for (const p of fresh) p.fresh = true;
          state.pendingNew += fresh.length;
          showNewToast(state.pendingNew);
        }
      } catch (_) { /* 下次事件再试 */ }
    }, 600);
  }

  function showNewToast(count) {
    const toast = $('newToast');
    $('newCount').textContent = String(count);
    toast.hidden = false;
    toast.onclick = () => {
      state.pendingNew = 0;
      toast.hidden = true;
      window.scrollTo({ top: 0, behavior: 'smooth' });
    };
  }

  /* ------------------------------------------------------------------ */
  /* 灯箱                                                                 */
  /* ------------------------------------------------------------------ */
  function openLightbox(index, trigger) {
    if (index < 0 || !state.photos.length) return;
    state.lightboxIndex = index;
    state.restoreFocus = trigger || null;
    const box = $('lightbox');
    box.classList.add('open');
    box.setAttribute('aria-hidden', 'false');
    document.body.classList.add('lightbox-open');
    renderLightbox();
  }
  function renderLightbox() {
    const photo = state.photos[state.lightboxIndex];
    if (!photo) return;
    const img = $('lbImage');
    img.classList.remove('ready');
    img.src = photo.url;
    img.alt = photo.caption || photo.stageName;
    const ready = () => img.classList.add('ready');
    if (img.decode) img.decode().then(ready).catch(ready); else img.onload = ready;
    $('lbCaption').textContent = [photo.caption, photo.stageName, timeText(photo.publishedAt || photo.capturedAt)].filter(Boolean).join(' · ');
    const dl = $('lbDownload');
    dl.href = photo.url;
    const ext = (photo.url.split('?')[0].match(/\.(jpe?g|png|webp)$/i) || [])[1] || 'jpg';
    dl.setAttribute('download', `${photo.stageName || 'photo'}-${photo.id.slice(0, 8)}.${ext}`);
    const prev = $('lbPrev'); const next = $('lbNext');
    prev.style.visibility = state.photos.length > 1 ? 'visible' : 'hidden';
    next.style.visibility = prev.style.visibility;
  }
  function stepLightbox(delta) {
    if (state.lightboxIndex < 0 || state.photos.length < 2) return;
    state.lightboxIndex = (state.lightboxIndex + delta + state.photos.length) % state.photos.length;
    renderLightbox();
  }
  function closeLightbox() {
    const box = $('lightbox');
    box.classList.remove('open');
    box.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('lightbox-open');
    state.lightboxIndex = -1;
    if (state.restoreFocus && document.contains(state.restoreFocus)) state.restoreFocus.focus({ preventScroll: true });
  }
  async function shareCurrent() {
    const photo = state.photos[state.lightboxIndex];
    if (!photo) return;
    const url = new URL(location.href);
    url.searchParams.set('photo', photo.id);
    const data = { title: photo.caption || photo.stageName || '照片', text: photo.caption || '', url: url.toString() };
    if (navigator.share) {
      try { await navigator.share(data); return; } catch (error) { if (error && error.name === 'AbortError') return; }
    }
    try {
      await navigator.clipboard.writeText(data.url);
      flashShare('链接已复制');
    } catch (_) {
      flashShare(data.url);
    }
  }
  let shareTimer = null;
  function flashShare(text) {
    const btn = $('lbShare');
    const original = btn.textContent;
    btn.textContent = text;
    clearTimeout(shareTimer);
    shareTimer = setTimeout(() => { btn.textContent = original; }, 2200);
  }

  /* ------------------------------------------------------------------ */
  /* Kiosk 轮播                                                           */
  /* ------------------------------------------------------------------ */
  function startKiosk() {
    const kiosk = $('kiosk');
    const wasOn = kiosk.classList.contains('on');
    if (!wasOn) {
      kiosk.classList.add('on');
      kiosk.setAttribute('aria-hidden', 'false');
      $('galleryQr').src='/api/live/qr';
      $('kioskUrl').textContent = location.origin + '/live';
    }
    const stage = $('kioskStage');
    const signature = state.photos.map((p) => p.id).join('|');
    if (stage.dataset.sig !== signature) {
      stage.dataset.sig = signature;
      stage.innerHTML = state.photos.length
        ? state.photos.map((photo) => `<div class="kiosk-slide"><img data-src="${esc(photo.url)}" alt="${esc(photo.caption || photo.stageName)}"></div>`).join('')
        : '<div class="kiosk-slide on"><div class="kiosk-empty">照片即将上线</div></div>';
      const slides = stage.querySelectorAll('.kiosk-slide');
      const preload = i => {
        const image=slides[i%slides.length]?.querySelector('img');
        if(image && !image.hasAttribute('src')) image.src=image.dataset.src;
      };
      preload(0);preload(1);
      if (slides.length) slides[0].classList.add('on');
      state.kioskIndex = 0;
      clearInterval(state.kioskTimer);
      state.kioskTimer = setInterval(() => {
        const current = stage.querySelectorAll('.kiosk-slide');
        if (current.length < 2) return;
        current[state.kioskIndex].classList.remove('on');
        state.kioskIndex = (state.kioskIndex + 1) % current.length;
        current[state.kioskIndex].classList.add('on');
        preload(state.kioskIndex+1);
      }, 6000);
    }
  }
  function stopKiosk() {
    const kiosk = $('kiosk');
    if (!kiosk.classList.contains('on')) return;
    kiosk.classList.remove('on');
    kiosk.setAttribute('aria-hidden', 'true');
    clearInterval(state.kioskTimer);
    $('kioskStage').innerHTML = '';
  }

  /* ------------------------------------------------------------------ */
  /* 启动                                                                 */
  /* ------------------------------------------------------------------ */
  function bind() {
    $('coverImage').addEventListener('click',()=>openLightbox(0,$('coverImage')));
    $('lbClose').addEventListener('click', closeLightbox);
    $('lbPrev').addEventListener('click', () => stepLightbox(-1));
    $('lbNext').addEventListener('click', () => stepLightbox(1));
    $('lbShare').addEventListener('click', shareCurrent);
    $('lightbox').addEventListener('click', (event) => { if (event.target === $('lightbox')) closeLightbox(); });
    document.addEventListener('keydown', (event) => {
      if (state.lightboxIndex >= 0) {
        if (event.key === 'Escape') { event.preventDefault(); closeLightbox(); }
        else if (event.key === 'ArrowLeft') { event.preventDefault(); stepLightbox(-1); }
        else if (event.key === 'ArrowRight') { event.preventDefault(); stepLightbox(1); }
      }
    });
    let touchStartY = null;
    $('lightbox').addEventListener('touchstart', (event) => { touchStartY = event.touches[0].clientY; }, { passive: true });
    $('lightbox').addEventListener('touchend', (event) => {
      if (touchStartY === null) return;
      const dy = event.changedTouches[0].clientY - touchStartY;
      if (dy > 60) closeLightbox();
      touchStartY = null;
    }, { passive: true });
  }

  async function init() {
    state.kiosk = kioskWanted;
    bind();
    try {
      await loadLive();
    } catch (error) {
      /* 绝不在画廊页面露出英文网络报错（如 Failed to fetch），统一优雅中文兜底。 */
      $('standby').hidden = false;
      $('cover').hidden = true;
      $('liveMeta').textContent = '暂时无法读取活动信息';
      $('standby').querySelector('h2').textContent = '画廊暂时离线';
      $('standby').querySelector('p').textContent = '与本地导播服务连接暂时中断，请稍候自动重连。';
    }
    connectStream();
    const wanted = new URLSearchParams(location.search).get('photo');
    if (wanted) {
      const index = state.photos.findIndex((p) => p.id === wanted);
      if (index >= 0) openLightbox(index, null);
    }
  }
  init();
})();
