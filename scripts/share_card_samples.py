"""Draw every share card style from two sample sessions into samples/ (run from the repo root):

    python scripts/share_card_samples.py [a photo to put behind the photo styles]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from workouts import share_card  # noqa: E402

PR_DAY = {"template_key": "push", "weekday": "wed", "minutes": 48, "volume_lb": 8040, "pr_count": 1, "sets_done": 13,
          "pr_details": [{"slug": "bench_press", "prev_weight": 185.0, "prev_reps": 3}],
          "exercises": [{"label": "Bench press", "slug": "bench_press", "pr": True, "sets": [(185.0, 5), (185.0, 5), (190.0, 4), (185.0, 5)]},
                        {"label": "Incline DB press", "slug": "incline_db_press", "pr": False, "sets": [(65.0, 10), (65.0, 9), (65.0, 8)]},
                        {"label": "Cable fly", "slug": "cable_fly", "pr": False, "sets": [(30.0, 12), (30.0, 12), (30.0, 11)]},
                        {"label": "Tricep pushdown", "slug": "tricep_pushdown", "pr": False, "sets": [(50.0, 12), (50.0, 12), (50.0, 10)]}]}
PLAIN_DAY = {**PR_DAY, "weekday": "mon", "volume_lb": 8205, "pr_count": 0, "pr_details": [],
             "exercises": [{**PR_DAY["exercises"][0], "pr": False, "sets": [(185.0, 5)] * 4}, *PR_DAY["exercises"][1:]]}

if __name__ == "__main__":
    photo = sys.argv[1] if len(sys.argv) > 1 else None
    out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "samples")
    os.makedirs(out, exist_ok=True)
    for name, s, when in (("pr", PR_DAY, "wed · dec 23"), ("no-pr", PLAIN_DAY, "mon · dec 21")):
        for style in share_card.STYLES:
            data, mime = share_card.render(style, s, photo=photo, label="push day", when=when, session_no=27, week=(3, 4))
            path = os.path.join(out, f"{name}-{style}.{'jpg' if mime == 'image/jpeg' else 'png'}")
            open(path, "wb").write(data)
            print(path, len(data))
    data, _ = share_card.render("sticker", PR_DAY, transparent=True, label="push day")
    open(os.path.join(out, "pr-sticker-transparent.png"), "wb").write(data)
