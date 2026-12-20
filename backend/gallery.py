"""Only re-encoded, metadata-free renditions may enter the public namespace."""
import hashlib
import io
import os
import uuid
from pathlib import Path
from PIL import Image, ImageOps
from .storage.db import database

def render(source, root):
    with Image.open(source) as im:
        image = ImageOps.exif_transpose(im).convert("RGB")
    image.info.clear()
    image.thumbnail((1600,1600), Image.Resampling.LANCZOS)
    root.mkdir(parents=True,exist_ok=True)
    names = []
    for fmt, quality in (("JPEG",90),("WEBP",76)):
        if fmt=="WEBP":
            image.thumbnail((480,1600),Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        image.save(buf,fmt,quality=quality)
        data = buf.getvalue()
        name = hashlib.sha256(data).hexdigest()+(".jpg" if fmt=="JPEG" else ".webp")
        target = root/name
        if not target.exists():
            tmp = root/uuid.uuid4().hex
            tmp.write_bytes(data)
            os.replace(tmp,target)
        names.append(name)
    return names

def prepare(photo_id, source, work):
    hd,thumb = render(Path(source),work/"renditions")
    with database() as db:
        db.execute("INSERT OR REPLACE INTO renditions VALUES(?,?,?,?)",(photo_id,str(source),hd,thumb))
    return hd,thumb
