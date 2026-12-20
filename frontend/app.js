/* FrameDirector 导播台 · app.js
 * 零构建原生 ES2020，无外部依赖。所有英文枚举经 LABELS 翻译层上屏，UUID 不裸露。
 */
(() => {
  'use strict';

  /* ------------------------------------------------------------------ */
  /* 中文语义翻译层                                                       */
  /* ------------------------------------------------------------------ */
  const CLASS_LABEL = {
    KEEP: '精选', RESCUE: '待救', RESHOOT: '补拍', REJECT: '淘汰',
    AGENDA_OUT: '议程外', OFF_TOPIC: '无关内容', UNKNOWN: '待判',
  };
  const CLASS_TAG = {
    KEEP: 'mem', RESCUE: 'stage', RESHOOT: 'blur', REJECT: 'out',
    AGENDA_OUT: 'out', OFF_TOPIC: 'out', UNKNOWN: 'out',
  };
  const STATE_LABEL = {
    RECEIVED: '已接收', STABLE: '已稳定', NORMALIZED: '已归一化', FAST_SCORED: '快评分完成',
    GROUPED: '已分组', VLM_SCORED: '模型已判读', KEEP: '精选', RESCUE: '待救片',
    REJECT: '已淘汰', UNKNOWN: '待判', RESCUED: '已救片', CRITIC_PASS: '复评 通过',
    CRITIC_FAIL: '复评 回滚', PENDING_REVIEW: '待审批', APPROVED: '已通过',
    PUBLISHED: '已发布', FAILED: '处理失败',
  };
  const REASON_LABEL = {
    closed_eyes: '闭眼', underexposed: '严重欠曝', severe_blur: '主体虚焦',
    black_frame: '黑帧', duplicate_burst: '重复连拍', severe_overexposure: '过曝',
    mobile_screenshot_pattern: '手机截图', extreme_color_histogram: '极端色域',
    vlm_unavailable_local_fallback: '模型不可用 · 本地兜底', invalid_model_classification: '模型分类无效',
    blink_detector_available: '闭眼检测可用', blink_detector_unavailable: '闭眼检测不可用',
    blink_detector_pending: '闭眼检测中', blink_detector_skipped: '闭眼检测已跳过',
    blink_detector_failed: '闭眼检测失败', blink_detector_not_configured: ' 闭眼检测未配置',
    rescue_critic_failed: '救片 复评 未通过', output_conflict: '输出路径冲突',
    quality_gate_rejected: '质量门未通过', state_conflict: '状态已变更', photo_not_found: '照片不存在',
    plan_conflicts: '议程存在冲突', session_not_initialized: '活动尚未初始化',
    duration_required: '缺少顺延分钟数', change_not_understood: '未理解该指令',
    change_not_applied: '未应用任何变更', target_stage_not_found: '找不到目标阶段',
    schedule_missing: '议程缺少时间', invalid_duration: '顺延分钟数无效',
    insufficient_balance: '余额不足', retry_in_progress: '重试进行中',
    not_configured: '未配置', blocker: '阻断', warning: '预警',
    flash_low_light_conflict: '禁闪与暗场冲突', lighting_risk: '舞台光风险', backlight: '逆光风险',
    group_photo_zero_buffer: '合影无缓冲', single_photographer_overlap: '单机位时间重叠',
    parallel_venue_overlap: '并行场地重叠', model_review: '模型复核',
    reauthorize_api_key: '需要重新授权', network_error: '网络连接失败', request_failed: '请求失败',
    sha1_duplicate: '哈希一致，已跳过重复入库',
    'Model inference unavailable; only local measurements were used.': '模型未配置，已由本地快车道完成研判',
  };
  const REASON_TAG = {
    closed_eyes: 'blink', underexposed: 'blur', severe_blur: 'blur', black_frame: 'out',
    duplicate_burst: 'out', severe_overexposure: 'blur', mobile_screenshot_pattern: 'out',
    extreme_color_histogram: 'out', vlm_unavailable_local_fallback: 'agent',
    invalid_model_classification: 'agent', rescue_critic_failed: 'blink',
    output_conflict: 'blink', quality_gate_rejected: 'blur',
    flash_low_light_conflict: 'blink', lighting_risk: 'stage', backlight: 'stage',
    group_photo_zero_buffer: 'blur', single_photographer_overlap: 'blink', parallel_venue_overlap: 'blur',
    model_review: 'agent',
  };
  const EVENT_LABEL = {
    'photo.state_changed': '状态变更', 'photo.fast_scored': '本地快评分', 'photo.vlm_scored': '模型判读',
    'photo.blink_checked':'闭眼复核完成','photo.blink_alert': '闭眼预警', 'photo.blink_alert_failed': '闭眼检测失败',
    'photo.memory_updated': '记忆已更新', 'session.stage_corrected': '阶段自动纠偏',
    'session.gap_alert': '必拍缺口', 'cost.updated': '费用更新', 'photo.failed': '处理失败',
    'photo.duplicate_ignored': '重复上传已忽略', 'photo.rescue_preview_ready': '救片预览已就绪',
    'photo.rescue_rejected': '救片被拒绝', 'photo.xmp_exported': 'XMP 已导出',
    'session.initialized': '活动已初始化', 'plan.patched': '议程已重排',
  };
  const SEVERITY_LABEL = { blocker: '阻断', warning: '预警' };

  const humanize = (text) => String(text)
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());

  const label = (key, fallback) => {
    if (key === null || key === undefined || key === '') return fallback || '—';
    const text = String(key);
    if (REASON_LABEL[text]) return REASON_LABEL[text];
    const lower = text.toLowerCase();
    if (lower.startsWith('not_configured') || lower.startsWith('not configured')) return '模型未配置';
    if (lower.startsWith('failed:')) return `模型调用失败（${humanize(text.slice(7))}）`;
    if (/^(gateway|request_failed|request_or_validation_failed)/.test(lower)) return '模型判读失败，已使用本地结果';
    if (lower.startsWith('complete')) return '已完成';
    if (CLASS_LABEL[text]) return CLASS_LABEL[text];
    if (STATE_LABEL[text]) return STATE_LABEL[text];
    if (EVENT_LABEL[text]) return EVENT_LABEL[text];
    return fallback || humanize(text);
  };
  const reasonLabel = (key) => {
    if (key === null || key === undefined) return '—';
    const text = String(key);
    return REASON_LABEL[text] || text.replace(/_/g, ' · ');
  };
  const reasonTag = (key) => REASON_TAG[String(key)] || 'out';
  const shortId = (value) => (value ? String(value).slice(0, 8) : '—');
  const money = (amount, currency) => {
    if (amount === null || amount === undefined || amount === '') return '未定价';
    const numeric = Number(amount);
    const text = Number.isFinite(numeric) ? String(Number(numeric.toFixed(6))) : String(amount);
    return currency ? `${text} ${currency}` : text;
  };
  const clock = (iso) => {
    if (!iso) return '—';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso).slice(11, 16) || '—';
    return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
  };
  const timeText = (iso) => {
    if (!iso) return '—';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso).replace('T', ' ').slice(0, 19);
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  };
  const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const stageNameOf = (id) => state.stageNames.get(String(id)) || (id ? String(id) : '未归属阶段');

  /* ------------------------------------------------------------------ */
  /* 状态                                                                 */
  /* ------------------------------------------------------------------ */
  const state = {
    session: null,
    photos: new Map(),
    order: [],
    selectedId: null,
    selectedDetail: null,
    filter: 'PENDING_REVIEW',
    bursts: [],
    burstOpen: new Set(),
    lastEventId: 0,
    sse: null,
    costs: null,
    costsLoading: false,
    pendingRetry: null,
    pendingReauth: null,
    rejectReason: null,
    patrolAgenda: null,
    patrolCards: [],
    patrolResolved: new Set(),
    stageNames: new Map(),
    seenAlerts: new Set(),
    lastStageCorrection: null,
  };

  const $ = (id) => document.getElementById(id);
  const grid = $('photoGrid');
  const toasts = $('toasts');

  /* ------------------------------------------------------------------ */
  /* API 封装：拦截 402 / 重新授权，统一中文错误                           */
  /* ------------------------------------------------------------------ */
  class ApiError extends Error {
    constructor(code, message, status, detail, cause) {
      super(message);
      this.code = code; this.status = status; this.detail = detail; this.cause = cause;
    }
  }
  async function safeJson(response) {
    try { return await response.json(); } catch (_) { return null; }
  }
  async function api(path, options = {}) {
    const init = { ...options, headers: { ...(options.headers || {}) } };
    if (init.body && !(init.body instanceof FormData) && typeof init.body !== 'string') {
      init.body = JSON.stringify(init.body);
      init.headers['Content-Type'] = 'application/json';
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw new ApiError('network_error', '无法连接本地导播服务，请确认后端已启动。', 0, null, error);
    }
    if ([401,402,429].includes(response.status)) {
      const detail = (await safeJson(response.clone()))?.error;
      if (detail?.code === 'director_locked') location.reload();
      if (detail?.recovery_action) {
        showRecovery(detail);
        throw new ApiError(detail.code, '等待恢复模型调用', response.status, detail);
      }
    }
    if (!response.ok) {
      const payload = await safeJson(response);
      const detail = (payload && payload.error) || (payload && payload.detail) || {};
      const code = detail.code || (typeof detail === 'string' ? 'request_failed' : `http_${response.status}`);
      const message = (typeof detail === 'string' ? detail : null) || detail.message || detail.prompt || `请求失败（HTTP ${response.status}）`;
      throw new ApiError(code, message, response.status, detail);
    }
    return response;
  }
  const errorText = (error) => {
    if (error instanceof ApiError) {
      const translated = REASON_LABEL[error.code] || humanize(error.code || 'request_failed');
      return error.code === 'network_error' ? error.message : `${translated}：${error.message || '请稍后重试'}`;
    }
    return String(error && error.message ? error.message : error);
  };

  /* ------------------------------------------------------------------ */
  /* Toast / 对话框                                                      */
  /* ------------------------------------------------------------------ */
  function toast(text, kind = 'ok', ttl = 3000) {
    const node = document.createElement('div');
    node.className = `toast ${kind === 'ok' ? '' : kind}`;
    node.innerHTML = `<i></i><span>${escapeHtml(text)}</span>`;
    toasts.appendChild(node);
    setTimeout(() => { node.classList.add('out'); setTimeout(() => node.remove(), 220); }, ttl);
  }
  function openDialog(id) {
    const dialog = $(id);
    if (dialog && !dialog.open) dialog.showModal();
  }
  function closeDialog(id) {
    const dialog = $(id);
    if (dialog && dialog.open) dialog.close();
  }

  /* ------------------------------------------------------------------ */
  /* 数据加载                                                            */
  /* ------------------------------------------------------------------ */
  async function loadSession() {
    const data = await api('/api/session').then((r) => r.json());
    state.session = data;
    $('sessionName').textContent = data.event_name || '未初始化活动';
    state.stageNames = new Map();
    const stages = data.agenda && Array.isArray(data.agenda.stages) ? data.agenda.stages : [];
    for (const stage of stages) {
      const id = stage && (stage.id ?? stage.stage_id);
      if (id !== null && id !== undefined) state.stageNames.set(String(id), stage.name || stage.stage_name || String(id));
    }
    renderStages(data);
  }

  async function loadCosts() {
    if (state.costsLoading) return;
    state.costsLoading = true;
    try {
      const data = await api('/api/costs').then((r) => r.json());
      state.costs = data;
      renderCosts();
    } catch (error) {
      $('costValue').textContent = '读取失败';
      $('costDetail').textContent = errorText(error).slice(0, 24);
    } finally {
      state.costsLoading = false;
    }
  }

  async function loadPhotos() {
    const params = new URLSearchParams();
    if (state.filter) params.set('state', state.filter);
    params.set('limit', '200');
    const data = await api(`/api/photos?${params}`).then((r) => r.json());
    state.photos.clear();
    state.order = [];
    for (const item of data.items || []) {
      state.photos.set(item.id, item);
      state.order.push(item.id);
    }
    await loadBursts();
    renderGrid();
    if (state.selectedId && !state.photos.has(state.selectedId) && state.filter) selectPhoto(state.selectedId, true);
  }

  async function loadBursts() {
    try {
      const data = await api('/api/bursts').then((r) => r.json());
      state.bursts = (data.items || []).filter((group) => Array.isArray(group.photo_ids) && group.photo_ids.length > 1);
    } catch (_) {
      state.bursts = [];
    }
  }

  const burstFor = (photoId) => state.bursts.find((group) => group.photo_ids.includes(photoId));
  /* 优先消费后端标准相对 URL（/media/... 或以 / 开头），原样返回；仅当后端只给出本地绝对路径时才做最后降级映射。 */
  function mediaSrc(value) {
    if (!value) return null;
    const text = String(value).trim();
    if (!text) return null;
    if (text.startsWith('/media/') || text.startsWith('/') || /^(https?:)?\/\//i.test(text) || text.startsWith('data:')) return text;
    const normalized = text.replace(/\\/g, '/');
    const lower = normalized.toLowerCase();
    for (const [marker, prefix] of [['/data/photos/', '/media/photos/'], ['/incoming_photos/', '/media/incoming/']]) {
      const index = lower.lastIndexOf(marker);
      if (index >= 0) return prefix + encodeURI(normalized.slice(index + marker.length)).replace(/#/g, '%23').replace(/\?/g, '%3F');
    }
    return null;
  }
  /* 单张照片的可用原图：后端 image_url 优先，其次归一化/原始路径，最后 rescued_url。 */
  const originalUrl = (photo) => {
    if (!photo) return null;
    return mediaSrc(photo.image_url) || mediaSrc(photo.normalized_path) || mediaSrc(photo.source_path) || mediaSrc(photo.rescued_url);
  };
  /* 救片预览：rescued_url 优先，其次 preview_path。 */
  const previewUrl = (photo) => {
    if (!photo) return null;
    return mediaSrc(photo.rescued_url) || mediaSrc(photo.preview_path);
  };
  /* 闭眼标注缩略图：blink_annotated_url 优先，其次事件里的 thumbnail_url。 */
  const blinkThumbUrl = (data) => mediaSrc(data && (data.blink_annotated_url || data.thumbnail_url));

  async function loadDetail(photoId) {
    const detail = await api(`/api/photos/${encodeURIComponent(photoId)}`).then((r) => r.json());
    state.selectedDetail = detail;
    state.photos.set(photoId, { ...state.photos.get(photoId), ...detail });
    renderInspector();
    loadTrace(photoId);
    return detail;
  }

  async function loadTrace(photoId) {
    try {
      const data = await api(`/api/photos/${encodeURIComponent(photoId)}/events`).then((r) => r.json());
      if (state.selectedId === photoId) renderTrace(data.items || []);
    } catch (_) {
      if (state.selectedId === photoId) renderTrace([]);
    }
  }

  async function refreshAll() {
    try {
      await Promise.all([loadSession(), loadPhotos(), loadCosts()]);
    } catch (error) {
      toast(errorText(error), 'error', 4200);
    }
  }

  /* ------------------------------------------------------------------ */
  /* 渲染：成本胶囊与费用抽屉                                             */
  /* ------------------------------------------------------------------ */
  function renderCosts() {
    const data = state.costs;
    if (!data) return;
    const priced = ['partial','priced'].includes(data.pricing_status) && data.total_cost !== null && data.total_cost !== undefined;
    const capsule = $('costCapsule');
    capsule.classList.toggle('priced', priced);
    const photos=(data.per_photo || []).filter(x=>x.cost!=null && x.currency===data.currency);
    const per = priced && photos.length ? photos.reduce((sum,x)=>sum+Number(x.cost),0)/photos.length : null;
    if (priced) {
      $('costValue').textContent = (data.pricing_status==='partial'?'部分 ':'')+money(data.total_cost, data.currency);
      $('costDetail').textContent = `${data.priced_calls} 次已计费${per !== null ? ` · 均价 ${money(per, data.currency)}/张` : ''}`;
    } else {
      $('costValue').textContent = '未定价';
      $('costDetail').textContent = `${data.calls || 0} 次调用 · 未取得计费凭证`;
    }
    const metrics = $('costMetrics');
    if (metrics) {
      metrics.innerHTML = [
        [data.pricing_status==='partial'?'已核实部分':'本场实扣', priced ? money(data.total_cost, data.currency) : '未定价', priced],
        ['已计费调用', String(data.priced_calls ?? 0), false],
        ['单张均价', per !== null ? money(per, data.currency) : '—', priced],
        ['模型调用', String(data.calls ?? 0), false],
        ['输入词元', data.input_tokens === null ? '—' : String(data.input_tokens), false],
        ['输出词元', data.output_tokens === null ? '—' : String(data.output_tokens), false],
      ].map(([k, v, amber]) => `<div class="metric"><div class="k">${escapeHtml(k)}</div><div class="v ${amber ? 'amber' : ''}">${escapeHtml(v)}</div></div>`).join('');
    }
  }

  /* ------------------------------------------------------------------ */
  /* 渲染：左栏阶段                                                      */
  /* ------------------------------------------------------------------ */
  function renderStages(session) {
    const host = $('stages');
    const correction = $('stageCorrection');
    const stages = session && session.agenda && Array.isArray(session.agenda.stages) ? session.agenda.stages : [];
    const quotas = new Map();
    for (const item of (session && session.quotas) || []) {
      const key = String(item.stage_id);
      const entry = quotas.get(key) || { qualified: 0, total: 0 };
      const count = Number(item.count) || 0;
      entry.total += count;
      if (item.classification === 'KEEP' || item.classification === 'RESCUE') entry.qualified += count;
      quotas.set(key, entry);
    }
    if (!stages.length) {
      host.innerHTML = '<div class="muted small" style="padding:4px 6px">尚无议程。先在「场前排雷」中粘贴议程并锁定。</div>';
      correction.innerHTML = '';
      return;
    }
    const current = session ? session.current_stage_id : null;
    host.innerHTML = stages.map((stage) => {
      const id = String(stage.id ?? stage.stage_id);
      const quota = quotas.get(id) || { qualified: 0, total: 0 };
      const must = Array.isArray(stage.must_haves) ? stage.must_haves.length : 0;
      const progress = must > 0 ? Math.min(1, quota.qualified / must) : (quota.total > 0 ? 1 : 0);
      const gap = must > 0 && quota.qualified < must;
      const name = stage.name || stage.stage_name || id;
      return `<div class="stage-row ${String(current) === id ? 'current' : ''} ${gap ? 'gap' : ''}" data-stage="${escapeHtml(id)}">
        <div class="stage-row-top"><span class="stage-row-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span><span class="stage-row-count">${quota.qualified}/${must || '—'}</span></div>
        <div class="stage-track"><i style="transform:scaleX(${progress})"></i></div>
        ${gap ? `<div class="stage-gap"><span>必拍缺口 ${must - quota.qualified}</span><button type="button" data-patrol="${escapeHtml(id)}">阶段巡检</button></div>` : ''}
      </div>`;
    }).join('');
    correction.innerHTML = state.lastStageCorrection ? `
      <div class="correction-card">
        <div class="eyebrow">AGENT 已纠偏</div>
        <div class="body">${escapeHtml(stageNameOf(state.lastStageCorrection.previous))} → ${escapeHtml(stageNameOf(state.lastStageCorrection.current))}</div>
        <button type="button" id="revertStageBtn">恢复上一阶段</button>
      </div>` : '';
    const revert = $('revertStageBtn');
    if (revert) revert.addEventListener('click', revertStage);
  }

  async function revertStage() {
    if (!state.lastStageCorrection) return;
    const target = state.lastStageCorrection.previous;
    try {
      await api('/api/session/stage/revert', {
        method: 'POST',
        body: { restore_to_stage_id: target, expected_current_stage_id: state.lastStageCorrection.current },
      });
      state.lastStageCorrection = null;
      toast(`已恢复到「${stageNameOf(target)}」`);
      await refreshAll();
    } catch (error) {
      toast(errorText(error), 'error', 4200);
    }
  }

  async function patrolStage(stageId) {
    try {
      const result = await api(`/api/stages/${encodeURIComponent(stageId)}/patrol`, { method: 'POST' }).then((r) => r.json());
      const missing = Array.isArray(result.missing_must_haves) ? result.missing_must_haves.length : null;
      toast(missing === null ? `「${stageNameOf(stageId)}」巡检完成` : `「${stageNameOf(stageId)}」巡检完成，还缺 ${missing} 项必拍`, missing ? 'warn' : 'ok');
      await refreshAll();
    } catch (error) {
      toast(errorText(error), 'error', 4200);
    }
  }

  /* ------------------------------------------------------------------ */
  /* 渲染：照片网格                                                      */
  /* ------------------------------------------------------------------ */
  function visibleOrder() {
    /* 连拍组只显示代表帧；代表帧取当前可见集合内的第一张（而非全库第一张），避免代表帧被筛选掉后整组消失。 */
    const firstOfGroup = new Map();
    for (const id of state.order) {
      const group = burstFor(id);
      if (group && !firstOfGroup.has(group.burst_hint)) firstOfGroup.set(group.burst_hint, id);
    }
    return state.order.filter((id) => {
      const group = burstFor(id);
      return !group || firstOfGroup.get(group.burst_hint) === id || state.burstOpen.has(group.burst_hint);
    });
  }

  function renderGrid() {
    const fragment = document.createDocumentFragment();
    const ids = visibleOrder();
    if (!ids.length) {
      const empty = document.createElement('div');
      empty.className = 'empty';
      const pending = state.filter === 'PENDING_REVIEW';
      empty.innerHTML = `<strong>${pending ? '队列已清空' : '暂无照片'}</strong>${pending ? '新的照片完成分拣后会自动进入待审批。' : '切换筛选或上传照片后这里会更新。'}`;
      fragment.appendChild(empty);
    }
    for (const id of ids) {
      const card = buildCard(state.photos.get(id));
      if (card) fragment.appendChild(card);
    }
    grid.replaceChildren(fragment);
    updateQueueMeta();
  }

  function updateQueueMeta() {
    const meta = $('queueMeta');
    const pending = state.order.filter((id) => { const p = state.photos.get(id); return p && p.state === 'PENDING_REVIEW'; }).length;
    meta.textContent = `${state.order.length} 张 · 待审批 ${pending} · 连拍组 ${state.bursts.length}`;
  }

  function buildCard(photo) {
    if (!photo) return null;
    const group = burstFor(photo.id);
    const card = document.createElement('article');
    card.className = 'photo-card';
    card.dataset.id = photo.id;
    card.tabIndex = 0;
    card.setAttribute('role', 'button');
    card.setAttribute('aria-label', `照片 ${shortId(photo.id)}，${label(photo.classification, '待判')}`);
    const reasons = photoReasons(photo);
    const shown = reasons.slice(0, 2);
    const tags = shown.map((r) => `<span class="tag tag-${reasonTag(r)}">${escapeHtml(reasonLabel(r))}</span>`).join('')
      + (reasons.length > 2 ? `<span class="tag more">+${reasons.length - 2}</span>` : '');
    card.innerHTML = `
      <div class="photo-frame loading">
        <img alt="" decoding="async">
        ${photo.state === 'PENDING_REVIEW' ? '<span class="photo-state pending">待审</span>' : ''}
        ${photo.state === 'PUBLISHED' ? '<span class="photo-state published">已发布</span>' : ''}
        ${photo.state === 'RESCUE' || photo.state === 'CRITIC_PASS' ? '<span class="photo-state rescue">待救</span>' : ''}
        ${group && group.photo_ids.length > 1 ? `<span class="photo-burst expandable" data-burst="${escapeHtml(group.burst_hint)}" title="点击或按 S 展开连拍">${String(group.photo_ids.length).padStart(2, '0')} 张</span>` : ''}
      </div>
      <div class="photo-meta">
        <div class="photo-class"><span class="tag tag-${CLASS_TAG[photo.classification] || 'out'} cls">${escapeHtml(label(photo.classification, '待判'))}</span><span class="muted tiny">${escapeHtml(stageNameOf(photo.stage_id))}</span></div>
        <div class="photo-reasons">${tags}</div>
        <div class="photo-id">${escapeHtml(shortId(photo.id))} · ${escapeHtml(STATE_LABEL[photo.state] || label(photo.state))}</div>
      </div>`;
    if (state.selectedId === photo.id) card.classList.add('selected');
    card.addEventListener('click', (event) => {
      const burst = event.target.closest('[data-burst]');
      if (burst) { toggleBurst(burst.dataset.burst); return; }
      selectPhoto(photo.id);
    });
    card.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); selectPhoto(photo.id); }
    });
    hydrateImage(card.querySelector('.photo-frame'), originalUrl(photo));
    return card;
  }

  function photoReasons(photo) {
    const detail = state.selectedDetail && state.selectedDetail.id === photo.id ? state.selectedDetail : null;
    const source = detail || photo;
    const fast = source.fast_result || {};
    const vlm = source.vlm_result || {};
    const list = [...(Array.isArray(fast.reasons) ? fast.reasons : []), ...(Array.isArray(vlm.reasons) ? vlm.reasons : [])];
    if (source.failure_reason) list.push(source.failure_reason);
    return [...new Set(list.filter((item) => typeof item === 'string' && item))];
  }

  function hydrateImage(frame, url) {
    const img = frame.querySelector('img');
    /* 图像本身不拦截点击；连拍角标仍可点。卡片级监听始终可打开右侧审片检查器。 */
    img.style.pointerEvents = 'none';
    if (!url) {
      frame.classList.remove('loading');
      frame.classList.add('broken');
      frame.textContent = '暂无预览 · 点击查看详情';
      return;
    }
    img.src = url;
    const done = () => { frame.classList.remove('loading'); img.classList.add('ready'); };
    const fail = () => { frame.classList.remove('loading'); frame.classList.add('broken'); img.remove(); frame.textContent = '图像暂未加载 · 点击查看详情'; };
    if (img.decode) img.decode().then(done).catch(() => { if (img.complete && img.naturalWidth) done(); else fail(); });
    else img.onload = done; img.onerror = fail;
  }

  async function toggleBurst(hint) {
    if (!hint) return;
    if (state.burstOpen.has(hint)) {
      state.burstOpen.delete(hint);
      renderGrid();
      return;
    }
    state.burstOpen.add(hint);
    /* 组内帧可能被当前筛选掉（例如代表帧已发布、其余待审）：展开时把缺失的帧补进来。 */
    const group = state.bursts.find((g) => g.burst_hint === hint);
    const missing = group ? group.photo_ids.filter((id) => !state.photos.has(id)) : [];
    if (missing.length) {
      const results = await Promise.allSettled(missing.map((id) => api(`/api/photos/${encodeURIComponent(id)}`).then((r) => r.json())));
      for (const result of results) {
        if (result.status === 'fulfilled' && result.value && result.value.id) {
          state.photos.set(result.value.id, result.value);
          if (!state.order.includes(result.value.id)) state.order.push(result.value.id);
        }
      }
    }
    renderGrid();
  }

  function selectCardElement(id) {
    grid.querySelectorAll('.photo-card.selected').forEach((node) => node.classList.remove('selected'));
    const card = grid.querySelector(`.photo-card[data-id="${CSS.escape(String(id))}"]`);
    if (card) { card.classList.add('selected'); card.scrollIntoView({ block: 'nearest' }); }
  }

  async function selectPhoto(photoId, silent) {
    state.selectedId = photoId;
    selectCardElement(photoId);
    if (!silent) {
      try {
        await loadDetail(photoId);
      } catch (error) {
        toast(errorText(error), 'error', 3600);
      }
    }
  }

  function stepSelection(delta) {
    const ids = visibleOrder();
    if (!ids.length) return;
    let index = ids.indexOf(state.selectedId);
    index = index < 0 ? 0 : (index + delta + ids.length) % ids.length;
    selectPhoto(ids[index]);
  }

  /* ------------------------------------------------------------------ */
  /* 渲染：右栏检查器                                                     */
  /* ------------------------------------------------------------------ */
  function renderInspector() {
    const photo = state.selectedDetail;
    if (!photo) {
      $('selectedMeta').textContent = '选择一张照片查看暗房检查与记忆轨迹。';
      $('comparePanel').hidden = true;
      $('memoryPanel').hidden = true;
      $('rejectPanel').hidden = true;
      return;
    }
    const meta = $('selectedMeta');
    const cls = label(photo.classification, '待判');
    const st = STATE_LABEL[photo.state] || label(photo.state);
    const fast = photo.fast_result || {};
    const metrics = fast.metrics || {};
    const face = fast.face_detection || {};
    const vlm = photo.vlm_result || {};
    const rows = [
      ['分类', cls],
      ['状态', st],
      ['阶段', `${stageNameOf(photo.stage_id)}${photo.stage_confidence !== null && photo.stage_confidence !== undefined ? ` · 置信 ${(Number(photo.stage_confidence) * 100).toFixed(0)}%` : ''}`],
      ['拍摄时间', timeText(photo.capture_time)],
      ['画面亮度', metrics.mean_luminance !== undefined ? Number(metrics.mean_luminance).toFixed(1) : '—'],
      ['清晰度', metrics.laplacian_variance !== undefined ? Number(metrics.laplacian_variance).toFixed(1) : '—'],
      ['闭眼检测', face.status === 'available' ? (face.closed_eye_boxes && face.closed_eye_boxes.length ? `检出 ${face.closed_eye_boxes.length} 处` : '未见闭眼') : label(`blink_detector_${face.status || 'unknown'}`, '不可用')],
      ['模型状态', vlm.model_status ? (String(vlm.model_status).toLowerCase() === 'complete' ? '已完成' : label(vlm.model_status)) : (vlm.fallback ? '本地兜底' : '—')],
    ];
    meta.innerHTML = `<div><strong>${escapeHtml(vlm.caption || cls)}</strong></div>${rows.map(([k, v]) => `<div class="kv"><span>${escapeHtml(k)}</span><span>${escapeHtml(v)}</span></div>`).join('')}`;
    $('selectedMetaId').hidden = false;
    $('selectedMetaId').textContent = `ID ${shortId(photo.id)}`;

    /* 暗房对比 */
    const hasPreview = Boolean(previewUrl(photo));
    $('comparePanel').hidden = !hasPreview;
    if (hasPreview) {
      const before = originalUrl(photo);
      const after = previewUrl(photo);
      const compare = $('compareBox');
      const setPair = () => {
        $('compareBefore').src = before;
        $('compareAfter').src = after;
      };
      setPair();
      compare.style.setProperty('--split', '35%');
      $('compareRange').value = '35';
      $('compareHandle').style.left = '35%';
      const criticPassed = photo.state === 'CRITIC_PASS' || photo.state === 'PENDING_REVIEW' || photo.state === 'APPROVED' || photo.state === 'PUBLISHED';
      const fastSrc = photo.fast_result || {};
      const wbSkipped = Boolean(fastSrc.white_balance_skipped || (fastSrc.metrics && fastSrc.metrics.white_balance_skipped));
      $('prescription').innerHTML = [
        ['L 通道提亮', 'CLAHE 局部对比 · 保留肤色'],
        ['白平衡', wbSkipped ? '舞台光跳过白平衡' : '轻微中性校正'],
        ['复评 复评', criticPassed ? '通过 · 可进入审批' : '回滚 · 已判定不可救'],
      ].map(([k, v]) => `<div class="row"><b>${escapeHtml(k)}</b><span class="mono">${escapeHtml(v)}</span></div>`).join('');
    }

    /* 记忆闭环 */
    const rules = Array.isArray(photo.memory_rules) ? photo.memory_rules : [];
    $('memoryPanel').hidden = rules.length === 0;
    $('memoryList').innerHTML = rules.map((rule) => {
      const body = rule.markdown || (rule.rule && (rule.rule.lesson || rule.rule.reason)) || '';
      const isWrite = rule.trace === 'write';
      const summary = body ? String(body).replace(/^(approve|reject):\s*/i, (m) => (m.toLowerCase().startsWith('approve') ? '通过 · ' : '驳回 · ')) : '（无摘要）';
      const ruleIdShort = shortId(rule.rule_id);
      return `<div class="memory-card ${isWrite ? 'write' : ''}">
        <div class="head"><span>规则 ${escapeHtml(ruleIdShort)} · v${escapeHtml(rule.revision ?? 1)}</span><span class="trace-badge ${isWrite ? 'write' : 'read'}">${isWrite ? '写回' : rule.trace === 'applied' ? '判读已采用' : '仅读取'}</span></div>
        <p>${escapeHtml(summary)}</p>
        <div class="kv"><span>${isWrite ? '由本次审批生成' : '模型判读时读取'}</span><b>${isWrite ? '已同步记忆' : '来自长期记忆'}</b></div>
      </div>`;
    }).join('');

    /* 驳回原因面板 */
    const canDecide = photo.state === 'PENDING_REVIEW';
    $('rejectPanel').hidden = !canDecide;
    $('approveBtn').disabled = !canDecide;
    $('rejectBtn').disabled = !canDecide;
  }

  function renderTrace(items) {
    const host = $('trace');
    if (!items.length) {
      host.innerHTML = '<div class="muted small">暂无事件</div>';
      return;
    }
    host.innerHTML = items.slice(-40).reverse().map((item) => {
      const name = EVENT_LABEL[item.event_type] || label(item.event_type);
      const why = item.reason ? reasonLabel(item.reason) : '';
      const hl = item.event_type === 'photo.memory_updated' || item.event_type === 'photo.blink_alert';
      return `<div class="row ${hl ? 'highlight' : ''}"><time>${escapeHtml(timeText(item.created_at).slice(6))}</time><div class="what"><b>${escapeHtml(name)}</b>${item.from_state || item.to_state ? ` · ${escapeHtml(STATE_LABEL[item.from_state] || item.from_state || '—')} → ${escapeHtml(STATE_LABEL[item.to_state] || item.to_state || '—')}` : ''}</div>${why ? `<div class="why">${escapeHtml(why)}</div>` : ''}</div>`;
    }).join('');
  }

  /* ------------------------------------------------------------------ */
  /* 审批 / 驳回 / 发布                                                  */
  /* ------------------------------------------------------------------ */
  function lockUi() {
    $('approveBtn').classList.add('busy');
    $('rejectBtn').classList.add('busy');
  }
  function unlockUi() {
    $('approveBtn').classList.remove('busy');
    $('rejectBtn').classList.remove('busy');
  }
  function exitAnimation(photoId, direction) {
    const card = grid.querySelector(`.photo-card[data-id="${CSS.escape(String(photoId))}"]`);
    if (!card) return;
    card.classList.add(direction === 'left' ? 'leaving-left' : 'leaving-right');
    setTimeout(() => { card.remove(); updateQueueMeta(); }, 190);
  }

  async function approveAndPublish() {
    const photo = state.selectedDetail;
    if (!photo || photo.state !== 'PENDING_REVIEW') { toast('当前照片不在待审批状态', 'warn'); return; }
    lockUi();
    try {
      await api(`/api/photos/${encodeURIComponent(photo.id)}/decision`, {
        method: 'POST',
        body: { decision: 'approve', reason: '摄影师通过并发布', expected_state: 'PENDING_REVIEW' },
      });
      const publish = await api(`/api/photos/${encodeURIComponent(photo.id)}/publish`, {
        method: 'POST',
        body: { expected_state: 'APPROVED' },
      }).then((r) => r.json());
      state.photos.delete(photo.id);
      state.order = state.order.filter((id) => id !== photo.id);
      state.selectedId = null;
      state.selectedDetail = null;
      exitAnimation(photo.id, 'right');
      toast('已发布到 /live，并已写入 长期记忆', 'ok');
      if (publish && publish.state === 'PUBLISHED') loadCosts();
      renderInspector();
      updateQueueMeta();
      await loadSession();
    } catch (error) {
      toast(errorText(error), 'error', 4200);
      await loadDetail(photo.id);
    } finally {
      unlockUi();
    }
  }

  async function rejectCurrent(reasonText) {
    const photo = state.selectedDetail;
    if (!photo || photo.state !== 'PENDING_REVIEW') { toast('当前照片不在待审批状态', 'warn'); return; }
    const reason = String(reasonText || '').trim();
    if (!reason) { toast('请先选择或输入驳回原因', 'warn'); $('customReason').focus(); return; }
    lockUi();
    try {
      const result = await api(`/api/photos/${encodeURIComponent(photo.id)}/decision`, {
        method: 'POST',
        body: { decision: 'reject', reason, expected_state: 'PENDING_REVIEW' },
      }).then((r) => r.json());
      state.photos.delete(photo.id);
      state.order = state.order.filter((id) => id !== photo.id);
      state.selectedId = null;
      state.selectedDetail = null;
      exitAnimation(photo.id, 'left');
      toast(`已驳回 · 已写入 长期记忆（规则 ${shortId(result.memory_updates && result.memory_updates[0] ? result.memory_updates[0].rule_id : '')}）`, 'mem');
      state.rejectReason = null;
      document.querySelectorAll('.chip.active').forEach((node) => node.classList.remove('active'));
      $('customReason').value = '';
      renderInspector();
      updateQueueMeta();
      await loadSession();
    } catch (error) {
      toast(errorText(error), 'error', 4200);
      await loadDetail(photo.id);
    } finally {
      unlockUi();
    }
  }

  /* ------------------------------------------------------------------ */
  /* SSE 实时事件                                                        */
  /* ------------------------------------------------------------------ */
  function setLiveStatus(kind, text) {
    const node = $('liveState');
    node.classList.remove('online', 'offline', 'error');
    node.classList.add(kind);
    $('liveStateText').textContent = text;
  }

  function connectStream() {
    if (state.sse) { state.sse.close(); state.sse = null; }
    const url = state.lastEventId ? `/api/events/stream?after_id=${state.lastEventId}` : '/api/events/stream';
    const source = new EventSource(url + (url.includes('?') ? '&' : '?') + 'director=1');
    state.sse = source;
    source.onopen = () => setLiveStatus('online', '实时');
    source.onerror = () => {
      if (source.readyState === EventSource.CLOSED) setLiveStatus('error', '已断开');
      else if (source.readyState === EventSource.CONNECTING) setLiveStatus('error', '重连中');
    };
    const names = ['photo.state_changed', 'photo.fast_scored', 'photo.vlm_scored', 'photo.blink_checked', 'photo.blink_alert', 'photo.memory_updated', 'session.stage_corrected', 'session.gap_alert', 'cost.updated', 'photo.failed', 'photo.duplicate_ignored', 'photo.rescue_preview_ready'];
    for (const name of names) {
      source.addEventListener(name, (event) => {
        try {
          const data = JSON.parse(event.data);
          if (data.event_id) state.lastEventId = Math.max(state.lastEventId, Number(data.event_id));
          handleEvent(name, data);
        } catch (_) { /* 忽略无法解析的帧 */ }
      });
    }
    source.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.event_id) state.lastEventId = Math.max(state.lastEventId, Number(data.event_id));
      } catch (_) { /* 无 event name 的帧只推进游标 */ }
    };
  }

  let refreshTimer = null;
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => { loadPhotos().catch(() => {}); loadSession().catch(() => {}); }, 350);
  }

  function handleEvent(name, data) {
    if (name === 'photo.blink_alert') {
      showBlinkAlert(data);
      return;
    }
    if (name === 'photo.state_changed') {
      if (state.selectedId === data.photo_id) {
        if (data.to_state === 'PENDING_REVIEW' || data.from_state === 'PENDING_REVIEW') loadDetail(data.photo_id).catch(() => {});
      }
      scheduleRefresh();
      return;
    }
    if (name === 'photo.vlm_scored' || name === 'photo.fast_scored' || name === 'photo.blink_checked') {
      if (state.selectedId === data.photo_id) loadDetail(data.photo_id).catch(() => {});
      scheduleRefresh();
      return;
    }
    if (name === 'photo.memory_updated') {
      if (state.selectedId === data.photo_id) { loadDetail(data.photo_id).catch(() => {}); toast('记忆已写回 长期记忆', 'ok'); }
      return;
    }
    if (name === 'session.stage_corrected') {
      state.lastStageCorrection = { previous: data.previous_stage_id, current: data.current_stage_id };
      toast(`Agent 已纠偏 · ${stageNameOf(data.previous_stage_id)} → ${stageNameOf(data.current_stage_id)}`, 'agent', 5000);
      loadSession().catch(() => {});
      return;
    }
    if (name === 'session.gap_alert') {
      toast(`「${stageNameOf(data.stage_id)}」必拍缺口：已合格 ${data.qualified_count ?? 0} / 目标 ${data.target_count ?? '—'}`, 'warn', 5000);
      loadSession().catch(() => {});
      return;
    }
    if (name === 'cost.updated') {
      loadCosts();
      return;
    }
    if (name === 'photo.failed') {
      toast(`照片 ${shortId(data.photo_id)} 处理失败：${escapeHtml(reasonLabel(data.reason))}`, 'error', 5000);
      scheduleRefresh();
    }
  }

  /* ------------------------------------------------------------------ */
  /* 闭眼 10 秒快报                                                      */
  /* ------------------------------------------------------------------ */
  function showBlinkAlert(data) {
    if (!data || !data.photo_id) return;
    if(data.detected_at && Date.now()-Date.parse(data.detected_at)>10000) return;
    const key = String(data.event_id || data.photo_id);
    if (state.seenAlerts.has(key)) return;
    state.seenAlerts.add(key);
    const layer = $('blinkLayer');
    const card = document.createElement('div');
    card.className = 'blink-card';
    card.dataset.photo = data.photo_id;
    const thumbUrl = blinkThumbUrl(data);
    const reshoot = data.next_reshoot_at ? clock(data.next_reshoot_at) : null;
    card.innerHTML = `
      <div class="blink-thumb ${thumbUrl ? '' : 'loading'}" title="点击跳审片"><img alt="闭眼标注缩略图" ${thumbUrl ? `src="${escapeHtml(thumbUrl)}"` : ''}></div>
      <div class="blink-info">
        <div class="eyebrow">闭眼快报 · 10 秒窗口</div>
        <h4>检测到闭眼，需补拍</h4>
        <p>${reshoot ? `下个补拍窗 <strong>${escapeHtml(reshoot)}</strong>` : '暂无可用补拍窗口'} · 点击缩略图跳审片</p>
      </div>
      <button type="button" class="blink-close" aria-label="关闭快报">×</button>`;
    card.querySelector('.blink-thumb').addEventListener('click', () => { jumpToAlert(data.photo_id); card.remove(); });
    card.querySelector('.blink-close').addEventListener('click', () => {
      card.classList.add('leaving');
      setTimeout(() => card.remove(), 200);
    });
    layer.appendChild(card);
    if (!thumbUrl) {
      api(`/api/photos/${encodeURIComponent(data.photo_id)}/blink-report`, { method: 'POST' })
        .then((r) => r.json())
        .then((report) => {
          const img = card.querySelector('.blink-thumb img');
          const box = card.querySelector('.blink-thumb');
          const reportUrl = blinkThumbUrl(report);
          if (reportUrl && img) { img.src = reportUrl; box.classList.remove('loading'); }
          else if (box) { box.classList.remove('loading'); box.textContent = '无标注图'; }
          if (report && report.next_reshoot_at && !reshoot) {
            const p = card.querySelector('.blink-info p');
            if (p) p.innerHTML = `下个补拍窗 <strong>${escapeHtml(clock(report.next_reshoot_at))}</strong> · 点击缩略图跳审片`;
          }
        })
        .catch(() => { const box = card.querySelector('.blink-thumb'); if (box) { box.classList.remove('loading'); box.textContent = '无标注图'; } });
    }
  }

  async function jumpToAlert(photoId) {
    try {
      const detail = await api(`/api/photos/${encodeURIComponent(photoId)}`).then((r) => r.json());
      if (!state.photos.has(photoId)) {
        state.photos.set(photoId, detail);
        state.order.unshift(photoId);
      } else {
        state.photos.set(photoId, { ...state.photos.get(photoId), ...detail });
      }
      if (state.filter && detail.state !== state.filter) {
        state.filter = '';
        document.querySelectorAll('.filter').forEach((node) => node.classList.toggle('active', node.dataset.filter === ''));
      }
      renderGrid();
      await selectPhoto(photoId);
    } catch (error) {
      toast(errorText(error), 'error', 3600);
    }
  }

  /* ------------------------------------------------------------------ */
  /* 场前排雷 / 突发重排                                                  */
  /* ------------------------------------------------------------------ */
  function parseAgendaText(text) {
    const lines = String(text || '').split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const stages = [];
    const timeRange = /(\d{1,2}):(\d{2})\s*[-–—~至到]\s*(\d{1,2}):(\d{2})/;
    const timeStart = /(\d{1,2}):(\d{2})/;
    for (const raw of lines) {
      const range = raw.match(timeRange);
      const start = raw.match(timeStart);
      if (!range && !start) continue;
      const name = raw.replace(timeRange, '').replace(timeStart, '').replace(/^[\s·•\-—:：]+|[\s·•\-—:：]+$/g, '').trim() || '未命名环节';
      const pad = (h, m) => `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
      const stage = { id: `stage-${stages.length + 1}`, name: name.slice(0, 40), start: pad(range ? range[1] : start[1], range ? range[2] : start[2]) };
      if (range) stage.end = pad(range[3], range[4]);
      stages.push(stage);
    }
    return { source_text: text, stages };
  }

  async function runPatrolAudit() {
    const text = $('agendaInput').value;
    if (!text.trim()) { toast('请先粘贴议程文本', 'warn'); return; }
    let agenda;
    try {
      agenda = JSON.parse(text);
    } catch (_) {
      agenda = parseAgendaText(text);
    }
    if (!Array.isArray(agenda.stages)) agenda.stages = [];
    state.patrolAgenda = agenda;
    state.patrolResolved = new Set();
    const host = $('patrolResult');
    host.innerHTML = '<div class="muted small">正在解析并自检…</div>';
    try {
      const result = await api('/api/plan/audit', { method: 'POST', body: { agenda } }).then((r) => r.json());
      state.patrolCards = Array.isArray(result.conflicts) ? result.conflicts : [];
      $('patrolLockBtn').disabled = !result.valid;
      renderPatrolResult(result);
    } catch (error) {
      host.innerHTML = `<div class="conflict-card blocker"><span class="sev">阻断</span><div class="text">${escapeHtml(errorText(error))}</div></div>`;
      $('patrolLockBtn').disabled = true;
    }
  }

  function renderPatrolResult(result) {
    const host = $('patrolResult');
    const cards = state.patrolCards;
    const modelText = result.model_audit === 'complete' ? '模型交叉复核已完成' : (result.model_audit === 'not_configured' ? '模型未配置 · 仅本地规则自检' : `模型复核：${label(String(result.model_audit).split(':')[0])}`);
    const summary = `<div class="audit-summary"><span class="pill ${result.valid ? 'ok' : 'bad'}">${result.valid ? '可以锁定' : '存在阻断'}</span><span>${cards.length} 条提示 · ${escapeHtml(modelText)}</span></div>`;
    if (!cards.length) {
      host.innerHTML = `${summary}<div class="diff-empty">未发现时间重叠、禁闪暗场或合影无缓冲等问题。</div>`;
      return;
    }
    host.innerHTML = summary + cards.map((card, index) => {
      const sev = card.severity === 'blocker' ? 'blocker' : 'warning';
      const patrolStage = (state.patrolAgenda && Array.isArray(state.patrolAgenda.stages) ? state.patrolAgenda.stages : []).find((s) => String(s.id ?? s.stage_id) === String(card.stage_id));
      const where = card.stage_id ? ((patrolStage && (patrolStage.name || patrolStage.stage_name)) || stageNameOf(card.stage_id)) : '全场';
      return `<div class="conflict-card ${sev} ${card.resolved ? 'resolved' : ''}">
        <span class="sev">${escapeHtml(SEVERITY_LABEL[card.severity] || label(card.severity))}</span>
        <div class="text">${escapeHtml(card.message || label(card.code))}<span class="where">${escapeHtml(where)} · ${escapeHtml(card.code ? label(card.code) : '')}</span></div>
        <label><input type="checkbox" data-resolve="${escapeHtml(card.resolution_id || '')}" ${card.resolved ? 'checked' : ''}>已确认</label>
      </div>`;
    }).join('');
    host.querySelectorAll('[data-resolve]').forEach((box) => {
      box.addEventListener('change', () => {
        const id = box.dataset.resolve;
        if (!id) return;
        if (box.checked) state.patrolResolved.add(id); else state.patrolResolved.delete(id);
        const target = state.patrolCards.find((c) => c.resolution_id === id);
        if (target) target.resolved = box.checked;
        const blockers = state.patrolCards.some((c) => c.severity === 'blocker' && !c.resolved);
        $('patrolLockBtn').disabled = blockers;
        box.closest('.conflict-card').classList.toggle('resolved', box.checked);
      });
    });
  }

  async function lockAgenda() {
    if (!state.patrolAgenda) return;
    const agenda = { ...state.patrolAgenda, operator_resolved_conflicts: [...state.patrolResolved] };
    try {
      const result = await api('/api/session/initialize', { method: 'POST', body: { event_name: state.patrolAgenda.event_name || null, agenda } }).then((r) => r.json());
      toast(`活动「${result.session ? result.session.event_name : agenda.event_name}」已锁定，共 ${(result.stages || []).length} 个阶段`, 'ok');
      closeDialog('patrolDialog');
      await refreshAll();
    } catch (error) {
      toast(errorText(error), 'error', 4200);
    }
  }

  async function submitPatch(text) {
    const change = String(text || '').trim();
    if (change.length < 3) { toast('请描述具体变更，例如「开场拖堂 20 分钟」', 'warn'); return; }
    $('patchBtn').disabled = true;
    try {
      const result = await api('/api/plan/patch', { method: 'POST', body: { change } }).then((r) => r.json());
      renderPatchDiff(result.diff);
      openDialog('patchDialog');
      toast('议程已重排，变更如下', 'ok');
      await refreshAll();
    } catch (error) {
      if (state.pendingRetry) return;
      renderPatchError(error);
      openDialog('patchDialog');
    } finally {
      $('patchBtn').disabled = false;
    }
  }

  function renderPatchDiff(diff) {
    const host = $('patchResult');
    if (!diff) { host.innerHTML = '<div class="diff-empty">后端未返回变更明细。</div>'; return; }
    const before = new Map((diff.before && diff.before.stages || []).map((s) => [String(s.id ?? s.stage_id), s]));
    const after = diff.after && diff.after.stages || [];
    const rows = [];
    for (const stage of after) {
      const id = String(stage.id ?? stage.stage_id);
      const old = before.get(id) || {};
      const changes = [];
      for (const key of ['start', 'end', 'venue', 'flash_allowed']) {
        if (String(old[key] ?? '') !== String(stage[key] ?? '')) changes.push([key, old[key], stage[key]]);
      }
      if (Array.isArray(stage.risks) && stage.risks.length > (Array.isArray(old.risks) ? old.risks.length : 0)) changes.push(['risks', '', stage.risks[stage.risks.length - 1]]);
      if (changes.length) rows.push(`<div class="diff-stage"><div class="name">${escapeHtml(stage.name || id)}</div>${changes.map(([k, o, n]) => `<div class="diff-line"><span class="k">${escapeHtml({ start: '开始', end: '结束', venue: '场地', flash_allowed: '闪光', risks: '风险' }[k] || k)}</span><span><span class="old">${escapeHtml(o === '' || o === undefined ? '—' : (k === 'flash_allowed' ? (o ? '允许' : '禁止') : o))}</span><span class="arr">→</span><span class="new">${escapeHtml(n === '' || n === undefined ? '—' : (k === 'flash_allowed' ? (n ? '允许' : '禁止') : n))}</span></span></div>`).join('')}</div>`);
    }
    host.innerHTML = `<div class="audit-summary"><span class="pill ok">已应用</span><span>指令：${escapeHtml(diff.change || '')}</span></div><div class="diff-wrap">${rows.length ? rows.join('') : '<div class="diff-empty">议程没有可展示的字段差异。</div>'}</div>`;
  }

  function renderPatchError(error) {
    const host = $('patchResult');
    const detail = error && error.detail ? error.detail : {};
    host.innerHTML = `<div class="conflict-card blocker"><span class="sev">未应用</span><div class="text">${escapeHtml(errorText(error))}${detail.prompt ? `<span class="where">${escapeHtml(detail.prompt)}</span>` : ''}</div></div>`;
  }

  /* ------------------------------------------------------------------ */
  /* XMP 导出 / 场后复盘 / TokenPay                                      */
  /* ------------------------------------------------------------------ */
  async function exportXmp() {
    if (!state.selectedId) { toast('请先选择一张照片', 'warn'); return; }
    try {
      const result = await api(`/api/photos/${encodeURIComponent(state.selectedId)}/export-xmp`, { method: 'POST' }).then((r) => r.json());
      toast(`XMP 边车已导出 · ${result.stars} 星 · 标签 ${result.label}`, 'ok', 4200);
    } catch (error) {
      toast(errorText(error), 'error', 4200);
    }
  }

  async function runWrapUp() {
    const lines = $('wrapInput').value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    $('wrapRunBtn').disabled = true;
    try {
      const result = await api('/api/event/wrap-up', { method: 'POST', body: { remember: lines } }).then((r) => r.json());
      const box = $('wrapResult');
      box.hidden = false;
      box.textContent = result.markdown || '';
      toast(`复盘已生成${result.memory_written ? `，${result.memory_written} 条经验已写入长期记忆` : '（未写入记忆）'}`, 'ok', 4200);
    } catch (error) {
      toast(errorText(error), 'error', 4200);
    } finally {
      $('wrapRunBtn').disabled = false;
    }
  }

  async function loadTokenStatus() {
    try {
      const status = await api('/api/tokenpay/status').then((r) => r.json());
      const binding = {bound:'已绑定',missing:'未配置',configured:'已配置，待平台核验',mismatch:'归因地址已变更，需重新授权'};
      $('tokenStatus').textContent = 'TokenPay ' + (status.connected ? '已连接' : '未连接') + ' · 归因' + binding[status.binding] + ' ' + status.app_url;
      const h = await api('/api/health').then(r=>r.json());
      $('runtime').textContent = '本地数据库 · 并发读写模式\n已处理 ' + h.processed + ' 张　平均快车道 ' + (h.avg_fast_ms == null ? '暂无样本' : h.avg_fast_ms+' 毫秒') + '\n平均闭眼复核完成时间 ' + (h.avg_blink_ms==null?'暂无样本':h.avg_blink_ms+' 毫秒') + '\n人脸检测 ' + (h.mediapipe.status==='available'?'就绪':'不可用') + '　实例 ' + h.mediapipe.instances + '/' + h.mediapipe.capacity + '\n视觉模型 ' + (h.vlm==='configured'?'已配置，调用结果以审片记录为准':'未配置');

    } catch (error) {
      $('tokenStatus').textContent = errorText(error);
    }
  }

  async function startOauth() {
    const popup=window.open('about:blank','_blank');
    if(!popup){toast('请允许授权弹窗后重试','warn');return;}
    popup.opener=null;
    try {
      const previous = await api('/api/tokenpay/status').then(r=>r.json());
      const result = await api('/api/tokenpay/oauth/start', { method: 'POST', body: { key_name: 'framedirector' } }).then((r) => r.json());
      if (result.authorization_url) {
        toast('完成授权后将自动刷新绑定状态', 'ok', 5000);
        popup.location.replace(result.authorization_url);
        clearInterval(state.oauthTimer);
        const until = Date.now()+600000;
        state.oauthTimer=setInterval(async()=>{
          if(Date.now()>until) return clearInterval(state.oauthTimer);
          try {
            const current=await api('/api/tokenpay/status').then(r=>r.json());
            if(current.connected && current.revision && current.revision!==previous.revision){
              clearInterval(state.oauthTimer);
              await loadTokenStatus();
              toast('已连接，归因已绑定 '+current.app_url,'ok');
              if(state.pendingRetry) await retryOriginal();
            }
          } catch(e){ toast(errorText(e),'error'); clearInterval(state.oauthTimer); }
        },3000);
      }
    } catch (error) {
      popup.close();
      toast(errorText(error), 'error', 4200);
    }
  }

  async function readBalance() {
    const box = $('balanceResult');
    box.hidden = false;
    box.textContent = '正在读取余额…';
    try {
      const balance = await api('/api/tokenpay/balance').then((r) => r.json());
      box.textContent = '可用余额 '+balanceMoney(balance);
      if($('topupDialog').open) $('topupHint').textContent=box.textContent;
      toast('余额已刷新', 'ok');
    } catch (error) {
      box.textContent = errorText(error);
      toast(errorText(error), 'error', 4200);
    }
  }

  /* 充值与重试 */
  function balanceMoney(data) {
    const n=data?.balance?.balance;
    if(!Number.isSafeInteger(n)) throw new Error('余额格式无法识别');
    return '¥'+(n/1000000).toFixed(6);
  }
  function showRecovery(detail) {
    clearInterval(state.balanceTimer);
    const info=state.pendingRetry={action:detail.recovery_action,requestId:detail.request_id,retryUrl:'/api/llm/retry/'+encodeURIComponent(detail.request_id)};
    if(detail.recovery_action!=='top_up_balance'){
      closeDialog('topupDialog');
      $('quotaRetryBtn').hidden=detail.recovery_action!=='api_key_quota';
      $('reauthDialog').querySelector('h2').textContent=detail.recovery_action==='api_key_quota'?'周期额度用完，可等待重置或重新授权':'密钥需要重新授权';
      openDialog('reauthDialog');
      return;
    }
    openDialog('topupDialog');
    renderTopup();
    let baseline;
    const poll=async()=>{
      if(state.pendingRetry!==info || !$('topupDialog').open) return clearInterval(state.balanceTimer);
      try {
        const b=await api('/api/tokenpay/balance').then(r=>r.json());
        $('topupHint').textContent='可用余额 '+balanceMoney(b)+'，检测到充值后自动重试';
        const n=b.balance.balance;
        if(baseline!==undefined && n>baseline && state.pendingRetry===info) await retryOriginal();
        baseline=n;
      } catch(e){ $('topupHint').textContent=errorText(e); }
    };
    poll();
    state.balanceTimer=setInterval(poll,6000);
  }
  function renderTopup() {
    const info = state.pendingRetry || {};
    $('topupDetail').textContent = info.requestId ? `原请求 ID ${shortId(info.requestId)} 已保存，可直接重试。` : '原请求未带 ID，请回到原操作重试。';
    $('topupRetryBtn').disabled = !info.retryUrl;
    $('topupHint').textContent = info.retryUrl ? '' : '此请求没有可重试的 ID，关闭后请重新发起原操作。';
  }
  async function retryOriginal() {
    const info = state.pendingRetry;
    if (!info || !info.retryUrl) { toast('没有可重试的请求', 'warn'); return; }
    if(info.busy) return;
    info.busy=true;
    clearInterval(state.balanceTimer);
    $('topupRetryBtn').disabled = true;
    $('topupHint').textContent = '正在重试原请求…';
    try {
      const response = await api(info.retryUrl, { method: 'POST' });
      const body = await safeJson(response);
      closeDialog('topupDialog');
      state.pendingRetry = null;
      closeDialog('tokenDialog');
      toast('原请求重试成功', 'ok');
      await loadCosts();
      if(body?.diff){renderPatchDiff(body.diff);openDialog('patchDialog');await refreshAll();}
      else if(body?.conflicts){state.patrolCards=body.conflicts;renderPatrolResult(body);$('patrolLockBtn').disabled=!body.valid;}
      else if(body?.resumed){scheduleRefresh();}
      else if (body && typeof body === 'object') {
        const box = $('balanceResult');
        box.hidden = false;
        box.textContent = JSON.stringify(body, null, 2);
      }
    } catch (error) {
      info.busy=false;
      if([404,409].includes(error.status)) state.pendingRetry=null;
      if (error.code === 'insufficient_balance') { $('topupHint').textContent = '余额仍不足，请充值后再试。'; $('topupRetryBtn').disabled = false; }
      else if (error.code === 'reauthorize_api_key') { closeDialog('topupDialog'); }
      else { $('topupHint').textContent = errorText(error); $('topupRetryBtn').disabled = false; }
    }
  }

  /* ------------------------------------------------------------------ */
  /* 上传                                                                 */
  /* ------------------------------------------------------------------ */
  async function uploadFiles(files) {
    const list = Array.from(files || []).filter((file) => file && file.size);
    if (!list.length) return;
    let accepted = 0;
    for (const file of list) {
      const form = new FormData();
      form.append('file', file);
      try {
        const result = await api('/api/photos/upload', { method: 'POST', body: form }).then((r) => r.json());
        if (result && result.state === 'existing') toast(`${file.name} 已存在，已忽略重复上传`, 'warn');
        else accepted += 1;
      } catch (error) {
        toast(`${file.name} 上传失败：${errorText(error)}`, 'error', 4200);
      }
    }
    if (accepted) toast(`已接收 ${accepted} 张照片，正在后台分拣`, 'ok');
  }

  /* ------------------------------------------------------------------ */
  /* 初始化与事件绑定                                                     */
  /* ------------------------------------------------------------------ */
  function bindEvents() {
    $('filterRow').addEventListener('click', (event) => {
      const button = event.target.closest('.filter');
      if (!button) return;
      state.filter = button.dataset.filter || '';
      document.querySelectorAll('.filter').forEach((node) => node.classList.toggle('active', node === button));
      loadPhotos().catch((error) => toast(errorText(error), 'error'));
    });

    $('approveBtn').addEventListener('click', approveAndPublish);
    $('rejectBtn').addEventListener('click', () => {
      const photo = state.selectedDetail;
      if (!photo || photo.state !== 'PENDING_REVIEW') { toast('当前照片不在待审批状态', 'warn'); return; }
      const reason = state.rejectReason || $('customReason').value.trim();
      rejectCurrent(reason);
    });
    $('rejectCustomBtn').addEventListener('click', () => rejectCurrent($('customReason').value.trim()));
    $('reasonChips').addEventListener('click', (event) => {
      const chip = event.target.closest('.chip');
      if (!chip) return;
      document.querySelectorAll('.chip').forEach((node) => node.classList.toggle('active', node === chip));
      state.rejectReason = chip.dataset.reason;
      rejectCurrent(state.rejectReason);
    });

    $('patchForm').addEventListener('submit', (event) => {
      event.preventDefault();
      submitPatch($('patchInput').value);
    });
    $('patrolBtn').addEventListener('click', () => { openDialog('patrolDialog'); $('agendaInput').focus(); });
    $('patrolRunBtn').addEventListener('click', runPatrolAudit);
    $('patrolLockBtn').addEventListener('click', lockAgenda);
    $('costCapsule').addEventListener('click', () => { openDialog('costDialog'); loadCosts(); });
    $('exportBtn').addEventListener('click', exportXmp);
    $('costExportBtn').addEventListener('click', exportXmp);
    $('wrapBtn').addEventListener('click', () => openDialog('costDialog'));
    $('wrapRunBtn').addEventListener('click', runWrapUp);
    $('tokenBtn').addEventListener('click', () => {
      if(state.pendingRetry && !state.pendingRetry.busy){
        showRecovery({request_id:state.pendingRetry.requestId,recovery_action:state.pendingRetry.action});
      } else {openDialog('tokenDialog');loadTokenStatus();}
    });
    $('oauthBtn').addEventListener('click', startOauth);
    $('balanceBtn').addEventListener('click', readBalance);
    $('topupBalanceBtn').addEventListener('click', readBalance);
    $('topupRetryBtn').addEventListener('click', retryOriginal);
    $('reauthGoBtn').addEventListener('click', () => { closeDialog('reauthDialog'); openDialog('tokenDialog'); loadTokenStatus(); });
    $('quotaRetryBtn').addEventListener('click',()=>{closeDialog('reauthDialog'); retryOriginal();});
    $('reauthLaterBtn').addEventListener('click', () => closeDialog('reauthDialog'));

    $('stages').addEventListener('click', (event) => {
      const button = event.target.closest('[data-patrol]');
      if (button) patrolStage(button.dataset.patrol);
    });

    document.querySelectorAll('dialog .dialog-head button').forEach((button) => {
      button.addEventListener('click', () => { const dialog = button.closest('dialog'); if (dialog) dialog.close(); });
    });
    document.querySelectorAll('dialog').forEach((dialog) => {
      dialog.addEventListener('click', (event) => { if (event.target === dialog) dialog.close(); });
    });

    const dropzone = $('dropzone');
    $('fileInput').addEventListener('change', (event) => { uploadFiles(event.target.files); event.target.value = ''; });
    ['dragenter', 'dragover'].forEach((name) => dropzone.addEventListener(name, (event) => { event.preventDefault(); dropzone.classList.add('over'); }));
    ['dragleave', 'drop'].forEach((name) => dropzone.addEventListener(name, (event) => { event.preventDefault(); dropzone.classList.remove('over'); }));
    dropzone.addEventListener('drop', (event) => uploadFiles(event.dataTransfer.files));

    const range = $('compareRange');
    const applySplit = (value) => {
      $('compareBox').style.setProperty('--split', `${value}%`);
      $('compareHandle').style.left = `${value}%`;
    };
    range.addEventListener('input', () => applySplit(range.value));

    document.addEventListener('keydown', (event) => {
      const target = event.target;
      const typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);
      if (event.key === 'Escape') {
        const open = document.querySelector('dialog[open]');
        if (open) { open.close(); return; }
        if (typing) { target.blur(); return; }
        return;
      }
      if (typing) return;
      const anyDialog = document.querySelector('dialog[open]');
      if (anyDialog) return;
      if (event.key === 'ArrowLeft') { event.preventDefault(); stepSelection(-1); }
      else if (event.key === 'ArrowRight') { event.preventDefault(); stepSelection(1); }
      else if (event.key === 'p' || event.key === 'P') { event.preventDefault(); approveAndPublish(); }
      else if (event.key === 'a' || event.key === 'A') { event.preventDefault(); approveAndPublish(); }
      else if (event.key === 'r' || event.key === 'R' || event.key === 'x' || event.key === 'X') { event.preventDefault(); $('rejectBtn').click(); }
      else if (event.key === 's' || event.key === 'S') {
        /* 优先展开当前选中照片所在连拍组；未选中时展开第一张可见的连拍代表帧。 */
        const lead = state.selectedId && burstFor(state.selectedId) ? state.selectedId : visibleOrder().find((id) => burstFor(id));
        const group = lead ? burstFor(lead) : null;
        if (group) { event.preventDefault(); toggleBurst(group.burst_hint); }
      }
    });
  }

  async function init() {
    const access=await fetch('/api/access').then(r=>r.json());
    if(!access.authorized){
      $('gate').addEventListener('cancel',e=>e.preventDefault());
      $('gate').showModal();
      $('loginForm').onsubmit=async e=>{
        e.preventDefault();
        try {
          const res=await fetch('/api/access',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key:$('directorKey').value})});
          $('directorKey').value='';
          if(res.ok) location.reload();
          else $('loginStatus').textContent=res.status===429?'尝试过多，请稍后重试':'口令错误';
        }catch(e){$('loginStatus').textContent='连接失败，请重试';}
      };
      return;
    }
    setInterval(async()=>{
      if($('tokenDialog').open) await loadTokenStatus();
      if(state.pendingRetry) return;
      try{
        const pending=await api('/api/llm/pending').then(r=>r.json());
        if(pending.length && !state.pendingRetry)showRecovery(pending[0]);
      }catch(error){setLiveStatus('error','连接异常');}
    },5000);
    bindEvents();
    connectStream();
    try {
      await Promise.all([loadSession(), loadPhotos(), loadCosts()]);
    } catch (error) {
      setLiveStatus('error', '离线');
      grid.innerHTML = `<div class="empty"><strong>无法连接导播服务</strong>${escapeHtml(errorText(error))}</div>`;
      toast(errorText(error), 'error', 6000);
    }
  }
  init();
})();
