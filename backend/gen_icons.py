"""Одноразовая генерация apple-touch-icon.png из бренд-макета mo-ex-cite."""
from PIL import Image, ImageDraw, ImageFont

S = 512
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# скруглённый тёмный фон + тонкая рамка
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.22), fill=(11, 15, 20, 255),
                    outline=(31, 41, 55, 255), width=int(S * 0.03))

# линия роста портфеля (как в favicon.svg)
w = max(4, int(S * 0.0625))
pts = [(int(S * .16), int(S * .78)), (int(S * .38), int(S * .66)),
       (int(S * .53), int(S * .72)), (int(S * .84), int(S * .47))]
d.line(pts, fill=(63, 185, 80, 255), width=w, joint="curve")
d.line([(int(S * .70), int(S * .44)), (int(S * .86), int(S * .44)),
        (int(S * .86), int(S * .60))], fill=(63, 185, 80, 255), width=w)

# моно-вордмарк mo|ex
try:
    font = ImageFont.truetype("consola.ttf", int(S * 0.38))
except OSError:
    font = ImageFont.load_default(int(S * 0.38))
mo, ex = "mo", "ex"
w_mo = d.textlength(mo, font=font)
w_ex = d.textlength(ex, font=font)
x = (S - (w_mo + w_ex)) / 2
y = S * 0.28
d.text((x, y), mo, font=font, fill=(201, 212, 222, 255))
d.text((x + w_mo, y), ex, font=font, fill=(88, 166, 255, 255))

img.resize((180, 180), Image.LANCZOS).save("frontend/public/apple-touch-icon.png")
img.save("frontend/public/favicon-512.png")
print("written")
