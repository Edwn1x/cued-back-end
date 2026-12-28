"""
Generate the share card's tier-2 fixture (a committed PNG; rerun to rebuild).

    python3 tests/fixtures/generate_share_card_fixture.py

- mirror_pic.png — someone taking a mirror picture in a gym after a workout: a figure in a tank top holding a phone
  up, a mirror frame, a dumbbell rack and a bench behind them. Drawn, not photographed, like plate_meal.png:
  nobody's real picture belongs in the repo, and all the live check needs from it is that the coach reads "a
  person at the gym", not "a meal".
"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(__file__)
W, H = 900, 1200
WALL, FLOOR, FRAME = (203, 208, 214), (88, 92, 99), (60, 62, 68)
SKIN, HAIR, TOP, SHORTS, SHOE = (214, 170, 138), (52, 38, 30), (28, 30, 36), (70, 76, 90), (240, 240, 240)
STEEL, RUBBER, PAD = (150, 154, 160), (34, 35, 38), (150, 40, 44)


def _dumbbell(d, x, y, w):
    d.rectangle((x + 14, y + 9, x + w - 14, y + 15), fill=STEEL)
    for hx in (x, x + w - 16):
        d.rounded_rectangle((hx, y, hx + 16, y + 24), radius=4, fill=RUBBER)


def mirror_pic() -> Image.Image:
    img = Image.new("RGB", (W, H), WALL)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 930, W, H), fill=FLOOR)                                   # rubber floor
    d.rectangle((24, 24, W - 24, H - 24), outline=FRAME, width=18)            # the mirror's frame
    # a dumbbell rack behind them, three shelves
    for row, y in enumerate((560, 680, 800)):
        d.rectangle((70, y + 30, 400, y + 42), fill=FRAME)
        for i in range(4):
            _dumbbell(d, 84 + i * 78, y + 2, 64 - row * 4)
    d.rectangle((70, 560, 82, 930), fill=FRAME)
    d.rectangle((388, 560, 400, 930), fill=FRAME)
    # a flat bench and a barbell on the right
    d.rounded_rectangle((600, 800, 850, 836), radius=10, fill=PAD)
    d.rectangle((630, 836, 646, 930), fill=FRAME)
    d.rectangle((804, 836, 820, 930), fill=FRAME)
    d.rectangle((560, 700, 880, 710), fill=STEEL)
    for x in (572, 592, 836, 856):
        d.rounded_rectangle((x, 660, x + 16, 750), radius=5, fill=RUBBER)
    # the person, standing square to the mirror
    cx = 470
    d.rounded_rectangle((cx - 84, 900, cx - 14, 1120), radius=22, fill=SKIN)  # legs
    d.rounded_rectangle((cx + 14, 900, cx + 84, 1120), radius=22, fill=SKIN)
    d.rounded_rectangle((cx - 96, 1100, cx - 6, 1146), radius=16, fill=SHOE)
    d.rounded_rectangle((cx + 6, 1100, cx + 96, 1146), radius=16, fill=SHOE)
    d.rounded_rectangle((cx - 100, 760, cx + 100, 940), radius=26, fill=SHORTS)
    d.rounded_rectangle((cx - 150, 400, cx - 96, 700), radius=26, fill=SKIN)  # the arm at their side
    d.ellipse((cx - 156, 690, cx - 96, 750), fill=SKIN)
    d.polygon([(cx - 112, 400), (cx + 112, 400), (cx + 92, 790), (cx - 92, 790)], fill=TOP)   # tank top
    d.ellipse((cx - 128, 372, cx - 56, 444), fill=SKIN)                       # shoulders
    d.ellipse((cx + 56, 372, cx + 128, 444), fill=SKIN)
    d.rectangle((cx - 26, 330, cx + 26, 410), fill=SKIN)                      # neck
    d.ellipse((cx - 78, 180, cx + 78, 350), fill=SKIN)                        # head
    d.pieslice((cx - 84, 164, cx + 84, 330), 180, 360, fill=HAIR)
    # the other arm bent up, holding the phone in front of their face
    d.rounded_rectangle((cx + 92, 400, cx + 150, 560), radius=26, fill=SKIN)
    d.polygon([(cx + 96, 560), (cx + 150, 540), (cx + 96, 330), (cx + 50, 350)], fill=SKIN)
    d.rounded_rectangle((cx + 10, 196, cx + 112, 372), radius=16, fill=(18, 18, 20))          # phone, back to us
    d.ellipse((cx + 24, 210, cx + 50, 236), fill=(60, 62, 70))
    d.ellipse((cx + 56, 210, cx + 82, 236), fill=(60, 62, 70))
    return img


if __name__ == "__main__":
    mirror_pic().save(os.path.join(HERE, "mirror_pic.png"), optimize=True)
    print("wrote mirror_pic.png")
