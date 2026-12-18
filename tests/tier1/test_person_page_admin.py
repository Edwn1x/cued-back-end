"""The coach's page on a person shows on the admin person view's Coach brain tab."""
from __future__ import annotations

from tests.factories import make_user


def test_the_page_shows_in_the_coach_brain_tab(client, db, monkeypatch):
    import config
    from models import PersonPage
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "", raising=False)
    u = make_user(db, name="Sam")
    db.add(PersonPage(user_id=u.id, body="HOW TO COACH THEM\nShort texts, makes his own calls.", words=8, last_message_id=1))
    db.commit()
    r = client.get(f"/admin/user/{u.id}/debug?partial=1")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "The coach's page on them" in html and "Short texts, makes his own calls." in html
    assert "not shown to the coach yet" in html


def test_no_page_no_section(client, db, monkeypatch):
    import config
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "", raising=False)
    u = make_user(db, name="Sam")
    r = client.get(f"/admin/user/{u.id}/debug?partial=1")
    assert r.status_code == 200 and "The coach's page on them" not in r.get_data(as_text=True)
