from PIL import Image, ImageDraw
import numpy as np
img = Image.new('RGB', (800, 600), (18, 20, 24))
draw = ImageDraw.Draw(img)
draw.rectangle((0, 400, 800, 600), fill=(36, 38, 42))
for x in range(0, 800, 8):
    draw.line((x, 0, x, 600), fill=(28, 30, 34), width=2)
arr = np.asarray(img).astype(np.int16)
noise = np.random.default_rng(7).integers(-6, 7, arr.shape)
Image.fromarray(np.clip(arr + noise, 0, 255).astype('uint8')).save(r'E:/for hacksflow/docs/evidence/framedirector-evidence-20261219-202949/04_rescue_rollback/dark-source.jpg', quality=92)
