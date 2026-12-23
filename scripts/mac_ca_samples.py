"""Generate two anonymous, matching A4 fixtures for the offline and Mac tests."""
import io
from pathlib import Path
import sys

from PIL import Image, ImageDraw


def sample(answered):
    page = Image.new('RGB', (1240, 1754), 'white')
    draw = ImageDraw.Draw(page)
    draw.text((100, 110), 'Math practice', font_size=66, fill='black')
    draw.line((100, 225, 1140, 225), fill='black', width=4)
    draw.text((100, 310), 'Write the answer on the line.', font_size=41, fill='black')
    draw.text((100, 510), '1.    19  +  23  =', font_size=64, fill='black')
    draw.line((615, 594, 1015, 594), fill='black', width=4)
    if answered:
        draw.text((742, 489), '42', font_size=81, fill='#123A80')
    out = io.BytesIO()
    page.save(out, format='PNG', dpi=(150, 150))
    return out.getvalue()


if __name__ == '__main__':
    directory = Path(sys.argv[1])
    directory.mkdir(parents=True, exist_ok=True)
    for answered, name in [(False, '1-空白卷.png'), (True, '2-匿名作答卷.png')]:
        (directory / name).write_bytes(sample(answered))
