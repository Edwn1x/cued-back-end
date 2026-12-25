"""
Admin Dashboard — Cued
"""

ADMIN_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Cued — Admin</title>
<style>
:root{
  --bg:#050506;--bg2:#0A0A0C;--surface:#111114;--card:#19191D;
  --border:#1F1F24;--text:#F5F5F7;--text2:#A1A1A6;--text3:#6E6E73;
  --accent:#7C6EFF;--green:#30D158;--yellow:#FFD60A;--red:#FF453A;--blue:#0A84FF;
  --sidebar:220px;
}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,system-ui,sans-serif;background:var(--bg);color:var(--text);display:flex;min-height:100vh}

/* ── SIDEBAR ── */
.sidebar{width:var(--sidebar);background:var(--bg2);border-right:1px solid var(--border);display:flex;flex-direction:column;position:fixed;top:0;left:0;height:100vh;overflow-y:auto;z-index:10}
.sidebar-logo{padding:24px 20px 16px;border-bottom:1px solid var(--border)}
.sidebar-logo .wordmark{font-size:18px;font-weight:700;letter-spacing:-.5px}
.sidebar-logo .sub{font-size:11px;color:var(--text3);margin-top:2px}
.nav-section{padding:16px 12px 4px;font-size:10px;font-weight:600;color:var(--text3);text-transform:uppercase;letter-spacing:1.5px}
.nav-item{display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:8px;margin:2px 8px;cursor:pointer;font-size:13px;font-weight:500;color:var(--text2);transition:all .15s;border:none;background:none;width:calc(100% - 16px);text-align:left}
.nav-item:hover{background:rgba(255,255,255,.05);color:var(--text)}
.nav-item.active{background:rgba(124,110,255,.15);color:var(--accent)}
.nav-item .icon{width:16px;text-align:center;flex-shrink:0;font-size:14px}
.nav-item .badge-count{margin-left:auto;background:var(--accent);color:#fff;border-radius:10px;padding:1px 6px;font-size:10px;font-weight:700}
.sidebar-footer{margin-top:auto;padding:16px;border-top:1px solid var(--border);font-size:11px;color:var(--text3)}

/* ── MAIN ── */
.main{margin-left:var(--sidebar);flex:1;padding:32px;max-width:calc(100vw - var(--sidebar))}
.page{display:none}
.page.active{display:block}
.page-header{margin-bottom:28px}
.page-header h1{font-size:22px;font-weight:700;letter-spacing:-.4px}
.page-header p{color:var(--text3);font-size:13px;margin-top:4px}

/* ── STAT GRID ── */
.grid{display:grid;gap:12px;margin-bottom:28px}
.grid-4{grid-template-columns:repeat(4,1fr)}
.grid-3{grid-template-columns:repeat(3,1fr)}
.grid-2{grid-template-columns:repeat(2,1fr)}
.stat-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:20px}
.stat-label{font-size:10px;color:var(--text3);text-transform:uppercase;letter-spacing:1.5px;margin-bottom:8px}
.stat-val{font-size:30px;font-weight:700;letter-spacing:-1px;line-height:1}
.stat-sub{font-size:11px;color:var(--text3);margin-top:5px}
/* who is behind a today number: names under the card, newest first */
.who{margin-top:10px;display:flex;flex-wrap:wrap;gap:5px}
.who a{font-size:11px;color:var(--text2);text-decoration:none;background:rgba(124,110,255,.08);border:1px solid var(--border);border-radius:999px;padding:2px 8px;white-space:nowrap}
.who a:hover{border-color:var(--accent);color:var(--text)}
.who a span{color:var(--text3)}
.who a.core{border-color:rgba(74,222,128,.45)}
.who .more-toggle{font-size:11px;color:var(--accent);background:none;border:none;cursor:pointer;padding:2px 4px}
.who .extra{display:none}
.who.open .extra{display:inline-block}
.feed-bar{display:flex;gap:6px;align-items:center;margin-left:auto;font-weight:400}
.feed-bar button{font-size:11px;color:var(--text2);background:var(--card);border:1px solid var(--border);border-radius:999px;padding:3px 10px;cursor:pointer}
.feed-bar button.on{border-color:var(--accent);color:var(--text)}
.feed-more{display:block;width:100%;padding:10px;font-size:12px;color:var(--accent);background:none;border:none;border-top:1px solid var(--border);cursor:pointer}
.msg-item.hidden{display:none}
.green{color:var(--green)}.yellow{color:var(--yellow)}.red{color:var(--red)}.blue{color:var(--blue)}.accent{color:var(--accent)}

/* ── SECTION ── */
.section{margin-bottom:32px}
.section-title{font-size:13px;font-weight:600;color:var(--text2);margin-bottom:12px;display:flex;align-items:center;gap:8px}
.section-title::after{content:'';flex:1;height:1px;background:var(--border)}

/* ── TABLE ── */
.table-wrap{background:var(--card);border:1px solid var(--border);border-radius:12px;overflow-x:auto}
/* Wide tables (waitlist = 15 cols) used to be clipped by overflow:hidden, hiding the
   right-hand columns AND the Activate button. Scroll sideways instead, and pin the
   action column so it's reachable without scrolling. */
#waitlist-table td:last-child,#waitlist-table th:last-child{position:sticky;right:0;background:var(--card);box-shadow:-8px 0 8px -8px rgba(0,0,0,.5);white-space:nowrap}
#waitlist-table td{white-space:nowrap;max-width:280px;overflow:hidden;text-overflow:ellipsis}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:var(--text3);font-size:10px;text-transform:uppercase;letter-spacing:1px;padding:10px 16px;border-bottom:1px solid var(--border);white-space:nowrap}
td{padding:10px 16px;border-bottom:1px solid var(--border);color:var(--text2)}
tr:last-child td{border-bottom:none}
tr.clickable{cursor:pointer}
tr.clickable:hover td{background:rgba(124,110,255,.05)}
.empty{color:var(--text3);font-size:13px;padding:32px;text-align:center}

/* ── BADGE ── */
.badge{display:inline-block;padding:2px 7px;border-radius:4px;font-size:10px;font-weight:600;letter-spacing:.3px}
.badge-green{background:rgba(48,209,88,.12);color:var(--green)}
.badge-yellow{background:rgba(255,214,10,.12);color:var(--yellow)}
.badge-red{background:rgba(255,69,58,.12);color:var(--red)}
.badge-gray{background:rgba(110,110,115,.12);color:var(--text3)}
.badge-blue{background:rgba(10,132,255,.12);color:var(--blue)}
.badge-accent{background:rgba(124,110,255,.12);color:var(--accent)}

/* ── MESSAGES FEED ── */
.msg-feed{background:var(--card);border:1px solid var(--border);border-radius:12px;overflow:hidden;max-height:520px;overflow-y:auto}
.msg-item{padding:10px 16px;border-bottom:1px solid var(--border);display:grid;grid-template-columns:130px 100px 18px 1fr 80px;gap:8px;font-size:12px;cursor:pointer;transition:background .15s;align-items:center}
.msg-item:last-child{border-bottom:none}
.msg-item:hover{background:rgba(124,110,255,.05)}
.msg-time{color:var(--text3);font-size:11px}
.msg-user{color:var(--accent);font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.msg-body{color:var(--text2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.msg-type{color:var(--text3);font-size:10px;text-align:right}

/* ── FORMS ── */
.form-row{display:flex;gap:8px;align-items:flex-start}
.form-row select,.form-row textarea,.form-row input{background:var(--surface);border:1px solid var(--border);border-radius:8px;color:var(--text);padding:9px 12px;font-size:13px;font-family:inherit}
.form-row select{flex-shrink:0}
.form-row textarea{flex:1;min-height:40px;resize:none}
.btn{border:none;border-radius:8px;padding:9px 18px;font-size:13px;font-weight:600;cursor:pointer;transition:opacity .15s}
.btn:hover{opacity:.85}
.btn-primary{background:var(--accent);color:#fff}
.btn-danger{background:rgba(255,69,58,.12);color:var(--red)}
.btn-warn{background:rgba(255,214,10,.12);color:var(--yellow)}
.btn-sm{padding:4px 10px;font-size:11px;border-radius:5px}

/* ── CHART BAR ── */
.bar-chart{display:flex;gap:10px;align-items:flex-end;height:80px;padding:0 4px}
.bar-col{flex:1;display:flex;flex-direction:column;align-items:center;gap:4px}
.bar-col .bar-count{font-size:11px;color:var(--text3)}
.bar-col .bar{width:100%;border-radius:3px 3px 0 0;min-height:2px;transition:height .3s}
.bar-col .bar-label{font-size:12px;font-weight:600;color:var(--text2)}

/* ── VIZ (admin_engagement charts) ── palette validated dark on --card: blue / orange / aqua */
.viz{--s1:#3987e5;--s2:#d95926;--s3:#199e70;--s4:#c98500;--muted:#4a4a52;--ink:var(--text);--ink2:var(--text2);--ink3:var(--text3)}
.viz-filters{display:flex;gap:6px;align-items:center;margin-bottom:12px}
.viz-filters span{font-size:11px;color:var(--text3);margin-right:4px}
.viz-filters button{background:transparent;border:1px solid var(--border);color:var(--text2);font-size:11px;padding:4px 10px;border-radius:6px;cursor:pointer}
.viz-filters button.on{background:rgba(124,110,255,.15);color:var(--accent);border-color:transparent}
.viz-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:28px}
.viz-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px 16px 10px;position:relative;min-width:0}
.viz-card.wide{grid-column:1 / -1}
.viz-head{display:flex;align-items:baseline;justify-content:space-between;gap:8px;margin-bottom:6px}
.viz-title{font-size:13px;font-weight:600;color:var(--text2)}
.viz-sub{font-size:11px;color:var(--text3);margin-top:2px}
.viz-tbtn{background:transparent;border:0;color:var(--text3);font-size:11px;cursor:pointer;padding:2px 6px}
.viz-tbtn:hover{color:var(--text2)}
.viz-legend{display:flex;flex-wrap:wrap;gap:4px 14px;margin:4px 0 6px;font-size:11px;color:var(--text2)}
.viz-legend i{display:inline-block;width:14px;height:2px;border-radius:1px;vertical-align:middle;margin-right:6px}
.viz-legend i.rect{height:10px;width:10px;border-radius:2px}
.viz-plot{position:relative;width:100%}
.viz-plot svg{display:block;width:100%;height:auto;overflow:visible}
.viz-plot svg text{font-family:inherit;font-size:10px;fill:var(--text3)}
.viz-plot .grid{stroke:var(--border);stroke-width:1}
.viz-plot .axis{stroke:#2a2a30;stroke-width:1}
.viz-plot .ln{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.viz-plot .mk{stroke:var(--card);stroke-width:2}
.viz-plot .xh{stroke:var(--text3);stroke-width:1;pointer-events:none}
.viz-plot .hit{fill:transparent;cursor:crosshair}
.viz-plot .barhit{fill:transparent}
.viz-plot .barhit:hover{fill:rgba(255,255,255,.04)}
.viz-plot .endlbl{fill:var(--text2);font-size:11px;font-weight:600}
.viz-tip{position:absolute;pointer-events:none;background:#0d0d10;border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:11px;color:var(--text2);min-width:120px;z-index:5;display:none;box-shadow:0 6px 20px rgba(0,0,0,.4)}
.viz-tip .t{color:var(--text3);margin-bottom:4px}
.viz-tip .r{display:flex;align-items:center;gap:8px;line-height:1.7}
.viz-tip .r i{display:inline-block;width:10px;height:2px;border-radius:1px}
.viz-tip .r b{color:var(--text);font-weight:600;min-width:28px;text-align:right;font-variant-numeric:tabular-nums}
.viz-table{display:none;max-height:260px;overflow:auto;margin-top:6px}
.viz-table table{font-size:11px;width:100%}
.viz-table th,.viz-table td{padding:4px 8px;text-align:right;font-variant-numeric:tabular-nums}
.viz-table th:first-child,.viz-table td:first-child{text-align:left}
.viz-card.tbl .viz-plot,.viz-card.tbl .viz-legend{display:none}
.viz-card.tbl .viz-table{display:block}
.viz-empty{color:var(--text3);font-size:12px;padding:40px 0;text-align:center}
.spark{display:block;width:100%;height:28px;margin-top:8px;overflow:visible}
@media(max-width:900px){.viz-grid{grid-template-columns:1fr}}

/* ── AGENT PIPELINE BADGES ── */
.pipeline{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px}
.pipe-badge{font-size:10px;padding:2px 7px;border-radius:4px;font-weight:500}

/* ── REFRESH BTN ── */
.fab{position:fixed;bottom:24px;right:24px;background:var(--accent);color:#fff;border:none;border-radius:980px;padding:11px 20px;font-size:13px;font-weight:600;cursor:pointer;box-shadow:0 4px 20px rgba(124,110,255,.3);z-index:100}
.fab:hover{opacity:.9}

/* ── INFO CARD ── */
.info-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:20px;margin-bottom:12px}
.info-row{display:flex;justify-content:space-between;align-items:baseline;padding:5px 0;border-bottom:1px solid var(--border);font-size:13px}
.info-row:last-child{border-bottom:none}
.info-key{color:var(--text3)}
.info-val{color:var(--text);font-weight:500;text-align:right;max-width:60%}

/* ── NOTICE ── */
.notice{background:rgba(255,214,10,.07);border:1px solid rgba(255,214,10,.2);border-radius:8px;padding:12px 16px;font-size:12px;color:var(--yellow);margin-bottom:20px}
</style>
</head>
<body>

<!-- ═══ SIDEBAR ═══ -->
<nav class="sidebar">
  <div class="sidebar-logo">
    <div class="wordmark">cued</div>
    <div class="sub">Admin Console</div>
  </div>

  <div class="nav-section">Overview</div>
  <button class="nav-item active" onclick="showPage('metrics',this)">
    <span class="icon">◈</span> Metrics
  </button>

  <div class="nav-section">Data</div>
  <button class="nav-item" onclick="showPage('users',this)">
    <span class="icon">◉</span> Users
    <span class="badge-count">{{ total_users }}</span>
  </button>
  <button class="nav-item" onclick="showPage('waitlist',this)">
    <span class="icon">◌</span> Waitlist
    {% if waitlist_count and waitlist_count > 0 %}
    <span class="badge-count">{{ waitlist_count }}</span>
    {% endif %}
  </button>
  <button class="nav-item" onclick="showPage('archived',this)">
    <span class="icon">◫</span> Archived
    {% if archived_count and archived_count > 0 %}
    <span class="badge-count">{{ archived_count }}</span>
    {% endif %}
  </button>
  <button class="nav-item" onclick="showPage('messages',this)">
    <span class="icon">◎</span> Messages
  </button>
  <button class="nav-item" onclick="showPage('meals',this)">
    <span class="icon">◍</span> Meals Logged
  </button>

  <div class="nav-section">Operations</div>
  <button class="nav-item" onclick="showPage('send',this)">
    <span class="icon">▷</span> Manual Send
  </button>
  <button class="nav-item" onclick="showPage('finances',this)">
    <span class="icon">◈</span> Finances
  </button>

  <div class="nav-section">System</div>
  <button class="nav-item" onclick="showPage('pipeline',this)">
    <span class="icon">⟡</span> Agent Pipeline
  </button>
  <button class="nav-item" onclick="showPage('retention',this)">
    <span class="icon">◈</span> Retention
  </button>

  <div class="nav-section">New console</div>
  <a class="nav-item" href="/admin" style="text-decoration:none">
    <span class="icon">←</span> Home
  </a>
  <a class="nav-item" href="/admin/people" style="text-decoration:none">
    <span class="icon">◉</span> People
  </a>
  <a class="nav-item" href="/admin/adoption" style="text-decoration:none">
    <span class="icon">◔</span> Adoption
  </a>
  <a class="nav-item" href="/admin/referrals" style="text-decoration:none">
    <span class="icon">◇</span> Referrals
  </a>

  <div class="nav-section">Debug</div>
  <a class="nav-item" href="/admin/insights" style="text-decoration:none">
    <span class="icon">◎</span> Insights
  </a>
  <a class="nav-item" href="/admin/system" style="text-decoration:none">
    <span class="icon">⚙</span> System Health
  </a>
  <a class="nav-item" href="/admin/heartbeat" style="text-decoration:none">
    <span class="icon">♥</span> Heartbeat
  </a>
  <a class="nav-item" href="/admin/consolidation" style="text-decoration:none">
    <span class="icon">◫</span> Memory Jobs
  </a>

  <div class="sidebar-footer">
    Last refreshed<br>{{ now }}
  </div>
</nav>

<!-- ═══ MAIN ═══ -->
<main class="main">

<!-- ─── METRICS ─── -->
<div id="page-metrics" class="page active">
  <div class="page-header">
    <h1>Metrics</h1>
    <p>Live beta overview — refreshes every 60s</p>
  </div>

  <div class="grid grid-4">
    <div class="stat-card">
      <div class="stat-label">Total Users</div>
      <div class="stat-val accent">{{ total_users }}</div>
      <div class="stat-sub">{{ active_users }} active</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Active Today</div>
      <div class="stat-val blue">{{ today_active }}</div>
      <div class="stat-sub">users who texted in today (Pacific day) · last text</div>
      <div class="who" data-who="active">
        {% for p in today_active_people %}
        <a href="/admin/user/{{ p.id }}" class="{{ 'extra' if loop.index > 6 else '' }}" title="{{ p.texts }} text{{ '' if p.texts == 1 else 's' }} today">{{ p.name }} <span>{{ p.at }}</span></a>
        {% endfor %}
        {% if today_active_people|length > 6 %}<button class="more-toggle" data-n="{{ today_active_people|length - 6 }}"></button>{% endif %}
      </div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Response Rate</div>
      <div class="stat-val {{ 'green' if response_rate >= 70 else 'yellow' if response_rate >= 40 else 'red' }}">{{ response_rate }}%</div>
      <div class="stat-sub">{{ total_received }} in / {{ total_sent }} out</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Meals Logged</div>
      <div class="stat-val green">{{ total_meals }}</div>
      <div class="stat-sub">{{ meals_today }} today</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Workouts Tracked</div>
      <div class="stat-val green">{{ total_workouts }}</div>
      <div class="stat-sub">{{ workouts_today }} today · {{ workouts_7d }} last 7d · card, text or said</div>
    </div>
  </div>

  <!-- Engaged-day numbers (admin_engagement.py) — the accurate read, beside the legacy
       text-in cards above, never replacing them. Full definitions on the Retention page. -->
  <div class="grid grid-4">
    <div class="stat-card">
      <div class="stat-label">Engaged Today</div>
      <div class="stat-val accent">{{ eng.today.engaged }}</div>
      <div class="stat-sub">{{ eng.today.core }} logged something · {{ eng.today.pull }} came to us · {{ eng.today.texted }} texted (their local day)</div>
      <div class="who" data-who="engaged">
        {% set engaged_people = eng.today_people | selectattr('engaged') | list %}
        {% for p in engaged_people %}
        <a href="/admin/user/{{ p.id }}" class="{{ 'core ' if p.core else '' }}{{ 'extra' if loop.index > 6 else '' }}" title="{{ 'logged something' if p.core else 'came to us, nothing logged' }}">{{ p.name }} <span>{{ 'logged' if p.core else 'came to us' }} · {{ p.at }}</span></a>
        {% endfor %}
        {% if engaged_people|length > 6 %}<button class="more-toggle" data-n="{{ engaged_people|length - 6 }}"></button>{% endif %}
      </div>
      <svg class="spark viz" data-spark="engaged" aria-label="engaged users per day, last 14 days"></svg>
    </div>
    {% for w in eng.windows if w.days in (7, 30) %}
    <div class="stat-card">
      <div class="stat-label">Engaged ({{ w.days }}d)</div>
      <div class="stat-val {{ 'green' if w.engaged_rate != '—' and (w.engaged * 100 // (w.eligible or 1)) >= (50 if w.days == 7 else 30) else 'yellow' }}">{{ w.engaged_rate }}</div>
      <div class="stat-sub">{{ w.engaged }} / {{ w.eligible }} engaged · {{ w.core }} logged · vs {{ w.texted }} texted</div>
    </div>
    {% endfor %}
    <div class="stat-card">
      <div class="stat-label">Depth</div>
      <div class="stat-val">{{ eng.depth_days_per_week }}</div>
      <div class="stat-sub">median engaged days / week, last {{ eng.window_days }}d · pull {{ eng.pull_rate }}</div>
    </div>
  </div>

  <div class="grid grid-4">
    <div class="stat-card">
      <div class="stat-label">Messages Sent</div>
      <div class="stat-val">{{ total_sent }}</div>
      <div class="stat-sub">by coach (outbound)</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Messages Received</div>
      <div class="stat-val">{{ total_received }}</div>
      <div class="stat-sub">from users</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Avg Day Rating</div>
      <div class="stat-val {{ 'green' if avg_rating >= 4 else 'yellow' if avg_rating >= 3 else 'red' if avg_rating > 0 else '' }}">{{ avg_rating if avg_rating > 0 else '—' }}</div>
      <div class="stat-sub">{{ total_ratings }} ratings submitted</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Weight Logs</div>
      <div class="stat-val">{{ total_weight_logs }}</div>
      <div class="stat-sub">weigh-ins recorded</div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Day Rating Distribution</div>
    {% if total_ratings > 0 %}
    <div class="info-card">
      <div class="bar-chart">
        {% for i in range(1,6) %}
        <div class="bar-col">
          <div class="bar-count">{{ rating_counts[i] }}</div>
          <div class="bar" style="height:{{ (rating_counts[i] / max_rating_count * 60) if max_rating_count > 0 else 0 }}px;background:{{ 'var(--red)' if i <= 2 else 'var(--yellow)' if i == 3 else 'var(--green)' }}"></div>
          <div class="bar-label">{{ i }}</div>
        </div>
        {% endfor %}
      </div>
    </div>
    {% else %}<p class="empty">No ratings submitted yet.</p>{% endif %}
  </div>

  <div class="section">
    <div class="section-title">Recent Activity <span class="feed-bar"><button data-feed-filter="all">Everything</button><button data-feed-filter="in">From users only</button></span></div>
    <div class="msg-feed" data-feed="metrics" data-step="20">
      {% for m in recent_messages[:120] %}
      <div class="msg-item" data-dir="{{ m.direction }}" title="{{ m.body[:300] }}" onclick="window.location.href='/admin/user/{{ m.user_id }}'">
        <div class="msg-time">{{ m.time }}</div>
        <div class="msg-user">{{ m.user_name }}</div>
        <div>{{ '→' if m.direction == 'out' else '←' }}</div>
        <div class="msg-body">{{ m.body[:160] }}{{ '…' if m.body|length > 160 else '' }}</div>
        <div class="msg-type">{{ m.message_type }}</div>
      </div>
      {% endfor %}
      {% if not recent_messages %}<p class="empty">No messages yet.</p>{% endif %}
    </div>
  </div>
</div>

<!-- ─── USERS ─── -->
<div id="page-users" class="page">
  <div class="page-header">
    <h1>Users</h1>
    <p>Click a row to view full profile and conversation</p>
  </div>

  <div style="display:flex;gap:10px;align-items:center;margin-bottom:14px;flex-wrap:wrap">
    <input id="user-search" type="text" placeholder="Search by name or phone..."
      oninput="filterUsers()"
      style="background:var(--surface);border:1px solid var(--border);border-radius:8px;color:var(--text);padding:8px 12px;font-size:13px;font-family:inherit;width:220px">
    <select id="user-sort" onchange="filterUsers()"
      style="background:var(--surface);border:1px solid var(--border);border-radius:8px;color:var(--text);padding:8px 12px;font-size:13px;font-family:inherit">
      <option value="newest">Sort: Newest</option>
      <option value="oldest">Sort: Oldest</option>
      <option value="alpha">Sort: A → Z</option>
      <option value="spend_desc">Sort: Most Spend</option>
      <option value="spend_asc">Sort: Least Spend</option>
      <option value="active">Sort: Most Active</option>
      <option value="msgs_desc">Sort: Most Messages</option>
    </select>
    <select id="user-filter-status" onchange="filterUsers()"
      style="background:var(--surface);border:1px solid var(--border);border-radius:8px;color:var(--text);padding:8px 12px;font-size:13px;font-family:inherit">
      <option value="all">All Statuses</option>
      <option value="active">Active (≤2 days)</option>
      <option value="quiet">Quiet (3–7 days)</option>
      <option value="silent">Silent (7+ days)</option>
    </select>
    <select id="user-filter-onboarding" onchange="filterUsers()"
      style="background:var(--surface);border:1px solid var(--border);border-radius:8px;color:var(--text);padding:8px 12px;font-size:13px;font-family:inherit">
      <option value="all">All Onboarding</option>
      <option value="complete">Complete</option>
      <option value="in_progress">In Progress</option>
      <option value="not_started">Not Started</option>
    </select>
    <span id="user-count-label" style="font-size:12px;color:var(--text3);margin-left:4px"></span>
  </div>

  <div class="table-wrap">
    <table id="users-table">
      <tr>
        <th>Name</th><th>Phone</th><th>Signed Up</th><th>Last Active</th>
        <th>Messages</th><th>Meals</th><th>Workouts</th><th>Avg Rating</th>
        <th>Spend</th><th>Onboarding</th><th>Status</th><th></th>
      </tr>
      {% for u in users %}
      <tr class="clickable user-row"
        onclick="window.location.href='/admin/user/{{ u.id }}'"
        data-name="{{ (u.full_name or u.name) | lower }}"
        data-phone="{{ u.phone }}"
        data-days-inactive="{{ u.days_inactive }}"
        data-onboarding="{{ u.onboarding_step }}"
        data-spend="{{ u.cost_usd }}"
        data-msgs="{{ u.msg_count }}"
        data-created="{{ u.created_ts }}">
        <td style="color:var(--text);font-weight:500">{{ u.name }}{% if u.full_name %}<div style="font-size:11px;font-weight:400;color:var(--text3)">{{ u.full_name }}</div>{% endif %}</td>
        <td>···{{ u.phone }}</td>
        <td>{{ u.signed_up }}</td>
        <td>{{ u.last_active }}</td>
        <td>{{ u.msg_count }}</td>
        <td>{{ u.meal_count }}</td>
        <td>{{ u.workout_count }}</td>
        <td>{{ u.avg_rating }}</td>
        <td>${{ u.cost_usd }}</td>
        <td>
          {% if u.onboarding_step >= 3 %}<span class="badge badge-green">DONE</span>
          {% elif u.onboarding_step > 0 %}<span class="badge badge-yellow">IN PROGRESS</span>
          {% else %}<span class="badge badge-gray">NOT STARTED</span>{% endif %}
        </td>
        <td>
          {% if u.days_inactive == 0 %}<span class="badge badge-green">ACTIVE TODAY</span>
          {% elif u.days_inactive <= 2 %}<span class="badge badge-green">ACTIVE</span>
          {% elif u.days_inactive <= 7 %}<span class="badge badge-yellow">QUIET</span>
          {% else %}<span class="badge badge-red">{{ u.days_inactive }}d SILENT</span>{% endif %}
        </td>
        <td onclick="event.stopPropagation()" style="white-space:nowrap">
          <button class="btn btn-warn btn-sm" title="Keep every row under this id, release the number so the next sign-up from it starts from zero. Restorable."
                  onclick="archiveUser({{ u.id }}, '{{ u.name|replace("'","\\'") }}')">Archive &amp; restart</button>
          <button class="btn btn-danger btn-sm" style="margin-left:6px" title="Permanently delete this account and ALL its data. Typed confirmation."
                  onclick="deleteForever({{ u.id }}, '{{ u.name|replace("'","\\'") }}')">Delete forever</button>
        </td>
      </tr>
      {% endfor %}
      {% if not users %}<tr><td colspan="12" class="empty">No users yet.</td></tr>{% endif %}
    </table>
  </div>
</div>

<!-- ─── MESSAGES ─── -->
<div id="page-messages" class="page">
  <div class="page-header">
    <h1>Messages</h1>
    <p>All {{ total_sent + total_received }} messages — click a row to open conversation</p>
  </div>

  <div class="grid grid-3" style="margin-bottom:20px">
    <div class="stat-card">
      <div class="stat-label">Outbound (Coach)</div>
      <div class="stat-val">{{ total_sent }}</div>
      <div class="stat-sub">sent to users</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Inbound (Users)</div>
      <div class="stat-val">{{ total_received }}</div>
      <div class="stat-sub">received from users</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Response Rate</div>
      <div class="stat-val {{ 'green' if response_rate >= 70 else 'yellow' if response_rate >= 40 else 'red' }}">{{ response_rate }}%</div>
      <div class="stat-sub">replies per coach message</div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Recent Messages <span class="feed-bar"><button data-feed-filter="all">Everything</button><button data-feed-filter="in">From users only</button></span></div>
    <div class="msg-feed" data-feed="activity" data-step="50">
      {% for m in recent_messages %}
      <div class="msg-item" data-dir="{{ m.direction }}" title="{{ m.body[:300] }}" onclick="window.location.href='/admin/user/{{ m.user_id }}'">
        <div class="msg-time">{{ m.time }}</div>
        <div class="msg-user">{{ m.user_name }}</div>
        <div>{{ '→' if m.direction == 'out' else '←' }}</div>
        <div class="msg-body">{{ m.body[:160] }}{{ '…' if m.body|length > 160 else '' }}</div>
        <div class="msg-type">{{ m.message_type }}</div>
      </div>
      {% endfor %}
      {% if not recent_messages %}<p class="empty">No messages yet.</p>{% endif %}
    </div>
  </div>
</div>

<!-- ─── WAITLIST ─── -->
<div id="page-waitlist" class="page">
  <div class="page-header">
    <h1>Waitlist</h1>
    <p>Sign-ups from cued.fit waiting for activation, with the profile they gave the sign-up chat. Activate sends the first text now — blue if they've already texted their line (iMessage ✓), otherwise SMS with the opt-in link.</p>
  </div>

  <div class="grid grid-3" style="margin-bottom:20px">
    <div class="stat-card">
      <div class="stat-label">Pending</div>
      <div class="stat-val">{{ waitlist_count }}</div>
      <div class="stat-sub">awaiting activation</div>
    </div>
  </div>

  {% if waitlist %}
  <div class="table-wrap">
    <table id="waitlist-table">
      <tr>
        <th>Name</th><th>Full name</th><th>Phone</th><th>Channel</th><th>Age</th><th>Gender</th><th>Goals</th>
        <th>Experience</th><th>Equipment</th><th>Obstacle</th><th>Email</th><th>Source</th>
        <th>Timezone</th><th>Joined Waitlist</th><th></th>
      </tr>
      {% for w in waitlist %}
      <tr data-id="{{ w.id }}">
        <td style="color:var(--text);font-weight:500">{{ w.name }}</td>
        <td>{{ w.full_name }}</td>
        <td>{{ w.phone_full }}</td>
        <td><span class="badge {{ w.channel[1] }}">{{ w.channel[0] }}</span></td>
        <td>{{ w.age }}</td>
        <td>{{ w.gender }}</td>
        <td>{{ w.goal }}</td>
        <td>{{ w.experience }}</td>
        <td>{{ w.equipment }}</td>
        <td>{{ w.obstacle }}</td>
        <td>{{ w.email }}</td>
        <td>{{ w.source }}</td>
        <td>{{ w.timezone }}</td>
        <td>{{ w.joined }}</td>
        <td>
          <button class="btn btn-primary btn-sm"
                  onclick="activateWaitlist({{ w.id }}, '{{ w.name|replace("'","\\'") }}', this)">
            Activate
          </button>
          <button class="btn btn-danger btn-sm" style="margin-left:6px"
                  onclick="removeWaitlist({{ w.id }}, '{{ w.name|replace("'","\\'") }}', this)">
            Remove
          </button>
        </td>
      </tr>
      {% endfor %}
    </table>
  </div>
  {% else %}
  <p class="empty">No one on the waitlist right now.</p>
  {% endif %}
</div>

<!-- ─── ARCHIVED ─── -->
<div id="page-archived" class="page">
  <div class="page-header">
    <h1>Archived</h1>
    <p>Accounts archived with "Archive &amp; restart": every row is kept under the old id, the number is released so a new sign-up from it starts from zero, and no sweep or send touches them. Restore puts the number back (refused while another account holds it). Delete forever is the only way anything here is removed.</p>
  </div>

  <div class="grid grid-3" style="margin-bottom:20px">
    <div class="stat-card">
      <div class="stat-label">Archived</div>
      <div class="stat-val">{{ archived_count }}</div>
      <div class="stat-sub">accounts kept, numbers released</div>
    </div>
  </div>

  {% if archived %}
  <div class="table-wrap">
    <table id="archived-table">
      <tr>
        <th>Name</th><th>Was</th><th>Archived</th><th>Signed Up</th>
        <th>Messages</th><th>Meals</th><th>Workout Sessions</th><th>Set Logs</th><th>Events</th><th>Wearable Days</th><th></th>
      </tr>
      {% for a in archived %}
      <tr class="clickable archived-row" data-id="{{ a.id }}" onclick="window.location.href='/admin/user/{{ a.id }}'">
        <td style="color:var(--text);font-weight:500">{{ a.name }} <span class="badge badge-gray" style="margin-left:6px">ID {{ a.id }}</span></td>
        <td>···{{ a.phone }}</td>
        <td>{{ a.archived }}</td>
        <td>{{ a.signed_up }}</td>
        <td>{{ a.messages }}</td>
        <td>{{ a.meals }}</td>
        <td>{{ a.workout_sessions }}</td>
        <td>{{ a.set_logs }}</td>
        <td>{{ a.events }}</td>
        <td>{{ a.wearable_days }}</td>
        <td onclick="event.stopPropagation()" style="white-space:nowrap">
          <button class="btn btn-primary btn-sm" onclick="restoreUser({{ a.id }}, '{{ a.name|replace("'","\\'") }}', this)">Restore</button>
          <button class="btn btn-danger btn-sm" style="margin-left:6px" onclick="deleteForever({{ a.id }}, '{{ a.name|replace("'","\\'") }}')">Delete forever</button>
        </td>
      </tr>
      {% endfor %}
    </table>
  </div>
  {% else %}
  <p class="empty">No archived accounts.</p>
  {% endif %}
</div>

<!-- ─── MEALS ─── -->
<div id="page-meals" class="page">
  <div class="page-header">
    <h1>Meals Logged</h1>
    <p>All meals captured via conversation</p>
  </div>

  <div class="grid grid-3" style="margin-bottom:20px">
    <div class="stat-card">
      <div class="stat-label">Total Meals</div>
      <div class="stat-val green">{{ total_meals }}</div>
      <div class="stat-sub">across all users</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Logged Today</div>
      <div class="stat-val">{{ meals_today }}</div>
      <div class="stat-sub">meals so far today</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Avg Calories</div>
      <div class="stat-val">{{ avg_meal_calories }}</div>
      <div class="stat-sub">per logged meal</div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Recent Meals</div>
    {% for day in grouped_meals %}
    <div style="margin-bottom:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 16px;background:var(--bg2);border:1px solid var(--border);border-radius:8px 8px 0 0">
        <span style="font-weight:600;font-size:13px">{{ day.date }}</span>
        <span style="font-size:12px;color:var(--text2)">{{ day.count }} meals &mdash; {{ day.total_calories }} cal / {{ day.total_protein }}g protein</span>
      </div>
      <div class="table-wrap" style="border-radius:0 0 12px 12px">
        <table>
          <tr><th>User</th><th>Time</th><th>Meal</th><th>Cal</th><th>Protein</th><th>Source</th><th>Confidence</th></tr>
          {% for m in day.meals %}
          <tr class="clickable" onclick="window.location.href='/admin/user/{{ m.user_id }}'">
            <td style="color:var(--accent);font-weight:500">{{ m.user_name }}</td>
            <td>{{ m.time_only }}</td>
            <td>{{ m.description[:60] }}{{ '…' if m.description|length > 60 else '' }}</td>
            <td>{{ m.calories }}</td>
            <td>{{ m.protein_g }}g</td>
            <td><span class="badge badge-{{ 'blue' if m.source == 'photo' else 'gray' }}">{{ m.source }}</span></td>
            <td><span class="badge badge-{{ 'green' if m.confidence == 'high' else 'yellow' if m.confidence == 'medium' else 'gray' }}">{{ m.confidence }}</span></td>
          </tr>
          {% endfor %}
        </table>
      </div>
    </div>
    {% endfor %}
    {% if not grouped_meals %}<p class="empty">No meals logged yet.</p>{% endif %}
  </div>
</div>

<!-- ─── MANUAL SEND ─── -->
<div id="page-send" class="page">
  <div class="page-header">
    <h1>Manual Send</h1>
    <p>Admin override — send a message as the coach to any user</p>
  </div>
  <div class="notice">⚠ This bypasses the AI entirely. Message will appear to come from the coach and log as outbound.</div>
  <div class="info-card">
    <form onsubmit="return sendManual(event)" style="display:flex;flex-direction:column;gap:12px">
      <div class="form-row">
        <select id="send-user" style="flex:1">
          {% for u in users %}<option value="{{ u.id }}">{{ u.name }} (···{{ u.phone }})</option>{% endfor %}
        </select>
      </div>
      <div class="form-row">
        <textarea id="send-body" placeholder="Type a message to send as coach…" style="flex:1;min-height:80px"></textarea>
      </div>
      <div>
        <button type="submit" class="btn btn-primary">Send Message</button>
      </div>
    </form>
  </div>
</div>

<!-- ─── FINANCES ─── -->
<div id="page-finances" class="page">
  <div class="page-header">
    <h1>Finances</h1>
    <p>Measured API cost + Twilio estimate (last 30 days)</p>
  </div>
  <div class="grid grid-3">
    <div class="stat-card">
      <div class="stat-label">Twilio (SMS)</div>
      <div class="stat-val">${{ twilio_cost }}</div>
      <div class="stat-sub">~$0.015/segment × {{ total_sent + total_received }} msgs (estimate)</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Model APIs (Anthropic + OpenAI)</div>
      <div class="stat-val">${{ api_cost_30d }}</div>
      <div class="stat-sub">measured from token_usage (30d)</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Total Burn</div>
      <div class="stat-val red">${{ total_cost }}</div>
      <div class="stat-sub">last 30 days</div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Run Rate</div>
    <div class="grid grid-3">
      <div class="stat-card">
        <div class="stat-label">Today (so far)</div>
        <div class="stat-val">${{ api_cost_today }}</div>
        <div class="stat-sub">API cost since UTC midnight</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Last 7 days</div>
        <div class="stat-val">${{ api_cost_7d }}</div>
        <div class="stat-sub">measured API cost</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Projected 30-day</div>
        <div class="stat-val">${{ run_rate_30d }}</div>
        <div class="stat-sub">7d average × 30</div>
      </div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Foreground vs Background (7d)</div>
    <div class="grid grid-2">
      <div class="stat-card">
        <div class="stat-label">Sonnet (foreground coaching)</div>
        <div class="stat-val">${{ cost_sonnet_7d }}</div>
        <div class="stat-sub">{{ pct_sonnet }}% of API cost (7d)</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Haiku (background extraction)</div>
        <div class="stat-val">${{ cost_haiku_7d }}</div>
        <div class="stat-sub">{{ pct_haiku }}% of API cost (7d)</div>
      </div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Unit Economics</div>
    <div class="grid grid-3">
      <div class="stat-card">
        <div class="stat-label">Cost / Active User / Day</div>
        <div class="stat-val">${{ cost_per_active_user_per_day }}</div>
        <div class="stat-sub">7d API ÷ distinct users ÷ 7</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Cost / Active User (30d burn)</div>
        <div class="stat-val">${{ cost_per_user }}</div>
        <div class="stat-sub">total burn ÷ active users</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Cost / Message (30d burn)</div>
        <div class="stat-val">${{ cost_per_msg }}</div>
        <div class="stat-sub">total burn ÷ total messages</div>
      </div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Prompt Cache Effectiveness (7d)</div>
    <div class="grid grid-2">
      <div class="stat-card">
        <div class="stat-label">Cache Read Ratio</div>
        <div class="stat-val">{{ cache_ratio }}%</div>
        <div class="stat-sub">cached / (fresh + write + read) input tokens</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">$ Saved by Cache</div>
        <div class="stat-val">${{ cache_saved_7d }}</div>
        <div class="stat-sub">vs full-price input (reads 0 until C1 is live)</div>
      </div>
    </div>
  </div>

  <div class="section">
    <div class="section-title">Cost by Call Site (7d)</div>
    <table class="table">
      <thead>
        <tr><th>Site</th><th>Calls</th><th>Cost (7d)</th><th>Avg $/call</th></tr>
      </thead>
      <tbody>
        {% for s in cost_by_site %}
        <tr>
          <td>{{ s.site }}</td>
          <td>{{ s.calls }}</td>
          <td>${{ "%.4f"|format(s.cost_usd) }}</td>
          <td>${{ "%.6f"|format(s.avg_cost_per_call) }}</td>
        </tr>
        {% endfor %}
        {% if not cost_by_site %}
        <tr><td colspan="4" style="opacity:0.6">No API calls in the last 7 days.</td></tr>
        {% endif %}
      </tbody>
    </table>
  </div>

  <div class="section">
    <div class="section-title">Notes</div>
    <div class="info-card">
      <div class="info-row"><span class="info-key">Twilio rate</span><span class="info-val">$0.0079/SMS segment (US), ~$0.015 fully loaded — volume estimate</span></div>
      <div class="info-row"><span class="info-key">Anthropic rate</span><span class="info-val">Measured per-call from token_usage. Sonnet 4.6: $3/$15 per 1M in/out. Haiku 4.5: $1/$5.</span></div>
      <div class="info-row"><span class="info-key">Cache multipliers</span><span class="info-val">Write 1.25× input rate; read 0.10× input rate (90% off)</span></div>
      <div class="info-row"><span class="info-key">Day bucket</span><span class="info-val">UTC midnight — see plan notes</span></div>
      <div class="info-row"><span class="info-key">Railway hosting</span><span class="info-val">Not included — check Railway dashboard</span></div>
    </div>
  </div>
</div>

<!-- ─── AGENT PIPELINE ─── -->
<div id="page-pipeline" class="page">
  <div class="page-header">
    <h1>Agent Pipeline</h1>
    <p>Routing breakdown — where messages are going</p>
  </div>
  <div class="section">
    <div class="section-title">Message Type Breakdown</div>
    <div class="table-wrap">
      <table>
        <tr><th>Message Type</th><th>Count</th><th>Share</th></tr>
        {% for mt in message_types %}
        <tr>
          <td>{{ mt.type }}</td>
          <td>{{ mt.count }}</td>
          <td>
            <div style="display:flex;align-items:center;gap:8px">
              <div style="height:6px;width:{{ mt.pct }}px;background:var(--accent);border-radius:3px;max-width:120px"></div>
              <span>{{ mt.pct }}%</span>
            </div>
          </td>
        </tr>
        {% endfor %}
        {% if not message_types %}<tr><td colspan="3" class="empty">No messages yet.</td></tr>{% endif %}
      </table>
    </div>
  </div>
</div>

<!-- ─── RETENTION ─── -->
<div id="page-retention" class="page">
  <div class="page-header">
    <h1>Retention</h1>
    <p>How many users stay active over time</p>
  </div>

  <!-- Trends (admin_engagement.py series). One filter row scopes every chart below it;
       the selection survives the 60s auto-reload via localStorage. -->
  <div class="viz">
    <div class="viz-filters" id="viz-range">
      <span>Range</span>
      <button data-weeks="4">4 weeks</button>
      <button data-weeks="8">8 weeks</button>
      <button data-weeks="12">12 weeks</button>
    </div>
    <div class="viz-grid">
      <div class="viz-card wide" id="viz-daily">
        <div class="viz-head">
          <div><div class="viz-title">Users per day</div><div class="viz-sub">engaged vs the legacy any-text count vs logged something — by each user's local day, complete days only</div></div>
          <button class="viz-tbtn" onclick="vizToggle('viz-daily')">table</button>
        </div>
        <div class="viz-legend"></div><div class="viz-plot"></div><div class="viz-table"></div>
      </div>
      <div class="viz-card" id="viz-weekly">
        <div class="viz-head">
          <div><div class="viz-title">Engaged users per week</div><div class="viz-sub">logged something, stacked with showed-up-only (card open, tapback, unprompted text) — current week faded</div></div>
          <button class="viz-tbtn" onclick="vizToggle('viz-weekly')">table</button>
        </div>
        <div class="viz-legend"></div><div class="viz-plot"></div><div class="viz-table"></div>
      </div>
      <div class="viz-card" id="viz-curves">
        <div class="viz-head">
          <div><div class="viz-title">Cohort curves</div><div class="viz-sub">% engaged in week N after activation — newest cohorts in colour, earlier in grey</div></div>
          <button class="viz-tbtn" onclick="vizToggle('viz-curves')">table</button>
        </div>
        <div class="viz-legend"></div><div class="viz-plot"></div><div class="viz-table"></div>
      </div>
    </div>
  </div>
  <div class="table-wrap" style="margin-bottom:24px">
    <table>
      <tr><th>Cohort</th><th>Users</th><th>Rate</th><th>Benchmark</th><th>Status</th></tr>
      <tr>
        <td>Day 1 — signed up</td>
        <td>{{ total_users }}</td><td>100%</td><td>—</td>
        <td><span class="badge badge-gray">BASELINE</span></td>
      </tr>
      <tr>
        <td>Day 1 — replied to first message</td>
        <td>{{ d1_responded }}</td><td>{{ d1_rate }}%</td><td>&gt;70%</td>
        <td><span class="badge {{ 'badge-green' if d1_rate >= 70 else 'badge-yellow' if d1_rate >= 40 else 'badge-red' }}">{{ 'STRONG' if d1_rate >= 70 else 'OK' if d1_rate >= 40 else 'WEAK' }}</span></td>
      </tr>
      <tr>
        <td>Day 7 — active in last 7 days</td>
        <td>{{ d7_active }} / {{ d7_eligible }}</td><td>{{ d7_rate }}%</td><td>&gt;50%</td>
        <td><span class="badge {{ 'badge-green' if d7_rate >= 50 else 'badge-yellow' if d7_rate >= 25 else 'badge-red' }}">{{ 'STRONG' if d7_rate >= 50 else 'OK' if d7_rate >= 25 else 'WEAK' }}</span></td>
      </tr>
      <tr>
        <td>Day 14 — active in last 14 days</td>
        <td>{{ d14_active }} / {{ d14_eligible }}</td><td>{{ d14_rate }}%</td><td>&gt;40%</td>
        <td><span class="badge {{ 'badge-green' if d14_rate >= 40 else 'badge-yellow' if d14_rate >= 20 else 'badge-red' }}">{{ 'STRONG' if d14_rate >= 40 else 'OK' if d14_rate >= 20 else 'WEAK' }}</span></td>
      </tr>
      <tr>
        <td>Day 30 — active in last 30 days</td>
        <td>{{ d30_active }} / {{ d30_eligible }}</td><td>{{ d30_rate }}%</td><td>&gt;30%</td>
        <td><span class="badge {{ 'badge-green' if d30_rate >= 30 else 'badge-yellow' if d30_rate >= 10 else 'badge-red' }}">{{ 'STRONG' if d30_rate >= 30 else 'OK' if d30_rate >= 10 else 'WEAK' }}</span></td>
      </tr>
    </table>
  </div>
  <p style="color:var(--text3);font-size:11px">Industry average day-30 retention: 3%. Coaching apps with high personalization can reach 40–60%. That's the target.</p>

  <!-- Engaged-day retention (admin_engagement.py): the same windows with a definition that
       counts what the product is for, beside the legacy "any inbound text" rows. -->
  <div class="section-title" style="margin-top:36px">Engaged, not just texting</div>
  <p style="color:var(--text3);font-size:12px;margin-bottom:12px">
    <b>Texted</b> = any inbound (the rows above). <b>Engaged</b> = a core action, or came to us unprompted
    (a text with no outbound of ours in the prior {{ eng.gap_min }} min, a card open, a tapback, a stat-card view).
    <b>Core</b> = logged a meal, a set, or a weigh-in. A bare reply to a ping is none of these.
  </p>
  <div class="table-wrap" style="margin-bottom:24px">
    <table>
      <tr><th>Window</th><th>Eligible</th><th>Texted (legacy)</th><th>Engaged</th><th>Core action</th></tr>
      {% for w in eng.windows %}
      <tr>
        <td>Last {{ w.days }} days</td>
        <td>{{ w.eligible }}</td>
        <td>{{ w.texted }} <span style="color:var(--text3)">({{ w.texted_rate }})</span></td>
        <td><b>{{ w.engaged }}</b> <span style="color:var(--text3)">({{ w.engaged_rate }})</span></td>
        <td>{{ w.core }} <span style="color:var(--text3)">({{ w.core_rate }})</span></td>
      </tr>
      {% endfor %}
    </table>
  </div>

  <div class="grid grid-4" style="margin-bottom:24px">
    <div class="stat-card">
      <div class="stat-label">Depth</div>
      <div class="stat-val accent">{{ eng.depth_days_per_week }}</div>
      <div class="stat-sub">median engaged days / week, last {{ eng.window_days }}d ({{ eng.depth_users }} users with any)</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Pull</div>
      <div class="stat-val blue">{{ eng.pull_rate }}</div>
      <div class="stat-sub">{{ eng.pull_days }} of {{ eng.engaged_days }} engaged days they came to us</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Nudge replies</div>
      <div class="stat-val">{{ eng.nudge_rate }}</div>
      <div class="stat-sub">{{ eng.nudges_answered }} of {{ eng.nudges }} proactive texts answered within {{ eng.reply_min }} min</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Presence log</div>
      <div class="stat-val" style="font-size:18px">{{ eng.presence_since or 'not yet' }}</div>
      <div class="stat-sub">card opens / tapbacks counted from this date; earlier card-only days are invisible</div>
    </div>
  </div>

  <div class="section-title">Weekly cohorts — engaged in week N after activation</div>
  <div class="table-wrap" style="margin-bottom:12px">
    <table>
      <tr><th>Cohort</th><th>Users</th>{% for wk in eng.cohort_weeks %}<th>{{ wk }}</th>{% endfor %}</tr>
      {% for c in eng.cohorts %}
      <tr{% if loop.last %} style="font-weight:600"{% endif %}>
        <td>{{ c.label }}</td><td>{{ c.users }}</td>
        <td>{{ c.w0 }}</td><td>{{ c.w1 }}</td><td>{{ c.w2 }}</td><td>{{ c.w4 }}</td>
      </tr>
      {% endfor %}
      {% if not eng.cohorts %}<tr><td colspan="6" class="empty">No activated users yet.</td></tr>{% endif %}
    </table>
  </div>
  <p style="color:var(--text3);font-size:11px">W0 = their first 7 days, W1 = days 8–14, W4 = days 29–35. A week counts only once it has fully elapsed for that user, so a fresh cohort shows "—" until then.</p>
</div>

</main>

<button class="fab" onclick="location.reload()">↻ Refresh</button>

<script>
function showPage(id, btn) {
  if (!document.getElementById('page-' + id)) return;
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.nav-item').forEach(b => b.classList.remove('active'));
  document.getElementById('page-' + id).classList.add('active');
  btn = btn || [...document.querySelectorAll('.nav-item')].find(b => (b.getAttribute('onclick') || '').indexOf("showPage('" + id + "'") > -1);
  if (btn) btn.classList.add('active');
  // the tab is in the URL (2026-12-16) so the new console's sidebar can link to it and the
  // 60-second reload comes back to the same tab instead of Metrics
  if (location.hash !== '#' + id) history.replaceState(null, '', '#' + id);
}
window.addEventListener('DOMContentLoaded', () => { const h = location.hash.slice(1); if (h) showPage(h); });

function filterUsers() {
  const search = (document.getElementById('user-search').value || '').toLowerCase();
  const sort = document.getElementById('user-sort').value;
  const statusFilter = document.getElementById('user-filter-status').value;
  const onboardingFilter = document.getElementById('user-filter-onboarding').value;

  const table = document.getElementById('users-table');
  const rows = Array.from(table.querySelectorAll('tr.user-row'));

  // Filter
  const visible = rows.filter(r => {
    const name = r.dataset.name || '';
    const phone = r.dataset.phone || '';
    if (search && !name.includes(search) && !phone.includes(search)) return false;

    const days = parseInt(r.dataset.daysInactive || 99);
    if (statusFilter === 'active' && days > 2) return false;
    if (statusFilter === 'quiet' && (days <= 2 || days > 7)) return false;
    if (statusFilter === 'silent' && days <= 7) return false;

    const step = parseInt(r.dataset.onboarding || 0);
    if (onboardingFilter === 'complete' && step < 2) return false;
    if (onboardingFilter === 'in_progress' && (step === 0 || step >= 2)) return false;
    if (onboardingFilter === 'not_started' && step !== 0) return false;

    return true;
  });

  // Hide all, show visible
  rows.forEach(r => r.style.display = 'none');

  // Sort visible
  visible.sort((a, b) => {
    if (sort === 'newest') return parseInt(b.dataset.created) - parseInt(a.dataset.created);
    if (sort === 'oldest') return parseInt(a.dataset.created) - parseInt(b.dataset.created);
    if (sort === 'alpha') return (a.dataset.name || '').localeCompare(b.dataset.name || '');
    if (sort === 'spend_desc') return parseFloat(b.dataset.spend) - parseFloat(a.dataset.spend);
    if (sort === 'spend_asc') return parseFloat(a.dataset.spend) - parseFloat(b.dataset.spend);
    if (sort === 'active') return parseInt(a.dataset.daysInactive || 99) - parseInt(b.dataset.daysInactive || 99);
    if (sort === 'msgs_desc') return parseInt(b.dataset.msgs) - parseInt(a.dataset.msgs);
    return 0;
  });

  // Re-append in sorted order and show
  const tbody = table.querySelector('tbody') || table;
  visible.forEach(r => {
    tbody.appendChild(r);
    r.style.display = '';
  });

  const label = document.getElementById('user-count-label');
  if (label) label.textContent = visible.length + ' of ' + rows.length + ' users';
}

// Init on page load
document.addEventListener('DOMContentLoaded', () => filterUsers());

// Account lifecycle (account_lifecycle.py). Archive keeps everything and releases the
// number; Restore reverses it; Delete forever is the one destructive door and needs a
// typed confirmation — the server refuses anything else with nothing touched.
async function archiveUser(userId, name) {
  if (!confirm('Archive & restart ' + name + ' (id ' + userId + ')?\\n\\nEvery row stays under this id (restorable from the Archived tab). Their number is released, so the next sign-up from it starts from zero as a NEW account. Nothing is sent to them.')) return;
  const res = await fetch('/admin/user/' + userId + '/archive', {method: 'POST'});
  const data = await res.json().catch(() => ({}));
  if (res.ok) location.reload();
  else alert('Error: ' + (data.message || 'Archive failed.'));
}

async function restoreUser(userId, name, btn) {
  if (!confirm('Restore ' + name + ' (id ' + userId + ')? Their number goes back on this account. Refused while another account holds it.')) return;
  if (btn) { btn.disabled = true; btn.textContent = 'Restoring…'; }
  const res = await fetch('/admin/user/' + userId + '/restore', {method: 'POST'});
  const data = await res.json().catch(() => ({}));
  if (res.ok) location.reload();
  else {
    alert('Error: ' + (data.message || 'Restore failed.'));
    if (btn) { btn.disabled = false; btn.textContent = 'Restore'; }
  }
}

async function deleteForever(userId, name) {
  const typed = prompt('PERMANENTLY delete ' + name + ' (id ' + userId + ') and ALL their data? This cannot be undone.\\n\\nType DELETE to confirm:');
  if (typed === null) return;
  const res = await fetch('/admin/user/' + userId + '/delete-forever', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({confirm: typed})
  });
  const data = await res.json().catch(() => ({}));
  if (res.ok) location.reload();
  else alert('Error: ' + (data.message || 'Delete refused.'));
}

async function activateWaitlist(userId, name, btn) {
  if (!confirm('Activate ' + name + '? This sends them their first text now.')) return;
  btn.disabled = true;
  btn.textContent = 'Activating…';
  try {
    const res = await fetch('/admin/user/' + userId + '/activate-waitlist', {method: 'POST'});
    const data = await res.json();
    if (data.status === 'ok') {
      // Remove the row in-place so the admin can keep working without a reload.
      const row = btn.closest('tr');
      if (row) row.remove();
    } else {
      alert('Error: ' + (data.message || 'Activation failed.'));
      btn.disabled = false;
      btn.textContent = 'Activate';
    }
  } catch (err) {
    alert('Network error. Try again.');
    btn.disabled = false;
    btn.textContent = 'Activate';
  }
}

async function removeWaitlist(userId, name, btn) {
  if (!confirm('Remove ' + name + ' from the waitlist? This deletes their sign-up. Nothing is sent to them. Cannot be undone.')) return;
  btn.disabled = true;
  btn.textContent = 'Removing…';
  try {
    const res = await fetch('/admin/user/' + userId + '/remove-waitlist', {method: 'POST'});
    const data = await res.json();
    if (data.status === 'ok') {
      const row = btn.closest('tr');
      if (row) row.remove();
    } else {
      alert('Error: ' + (data.message || 'Remove failed.'));
      btn.disabled = false;
      btn.textContent = 'Remove';
    }
  } catch (err) {
    alert('Network error. Try again.');
    btn.disabled = false;
    btn.textContent = 'Remove';
  }
}

async function sendManual(e) {
  e.preventDefault();
  const userId = document.getElementById('send-user').value;
  const body = document.getElementById('send-body').value;
  if (!body.trim()) return false;
  if (window._sendInFlight) return false;   // double-submit guard
  window._sendInFlight = true;
  try {
    const res = await fetch('/admin/send', {
      method: 'POST',
      headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: 'user_id=' + userId + '&body=' + encodeURIComponent(body)
    });
    const j = await res.json().catch(() => ({}));
    document.getElementById('send-body').value = '';
    alert(j.status === 'duplicate' ? 'Already sent that (duplicate ignored).' : 'Sent.');
  } finally {
    window._sendInFlight = false;
  }
  return false;
}

setTimeout(() => location.reload(), 60000);

// ─── Names under the today cards: six shown, the rest behind a toggle that survives the reload. ───
document.querySelectorAll('.who').forEach(box => {
  const btn = box.querySelector('.more-toggle');
  if (!btn) return;
  const key = 'cued_who_' + box.dataset.who;
  const paint = () => { btn.textContent = box.classList.contains('open') ? 'show fewer' : '+' + btn.dataset.n + ' more'; };
  if (localStorage.getItem(key) === '1') box.classList.add('open');
  paint();
  btn.addEventListener('click', () => { box.classList.toggle('open'); localStorage.setItem(key, box.classList.contains('open') ? '1' : '0'); paint(); });
});

// ─── Message feeds: everything or only what users sent, revealed a page at a time.
// The filter and how far each feed is opened both survive the 60s reload. ───
function paintFeeds() {
  const only = localStorage.getItem('cued_feed_filter') === 'in';
  document.querySelectorAll('[data-feed-filter]').forEach(b => b.classList.toggle('on', (b.dataset.feedFilter === 'in') === only));
  document.querySelectorAll('.msg-feed[data-feed]').forEach(feed => {
    const step = parseInt(feed.dataset.step, 10);
    const limit = parseInt(localStorage.getItem('cued_feed_n_' + feed.dataset.feed) || step, 10);
    let shown = 0, matching = 0;
    feed.querySelectorAll('.msg-item').forEach(row => {
      const match = !only || row.dataset.dir === 'in';
      if (match) matching += 1;
      const show = match && shown < limit;
      if (show) shown += 1;
      row.classList.toggle('hidden', !show);
    });
    let more = feed.querySelector('.feed-more');
    if (!more) {
      more = document.createElement('button');
      more.className = 'feed-more';
      more.addEventListener('click', () => {
        const cur = parseInt(localStorage.getItem('cued_feed_n_' + feed.dataset.feed) || step, 10);
        localStorage.setItem('cued_feed_n_' + feed.dataset.feed, cur + step);
        paintFeeds();
      });
      feed.appendChild(more);
    }
    more.style.display = matching > shown ? 'block' : 'none';
    more.textContent = 'Show ' + Math.min(step, matching - shown) + ' more (' + (matching - shown) + ' older loaded)';
  });
}
document.querySelectorAll('[data-feed-filter]').forEach(b => b.addEventListener('click', () => {
  localStorage.setItem('cued_feed_filter', b.dataset.feedFilter); paintFeeds();
}));
paintFeeds();

// ─── VIZ: engaged-day charts (admin_engagement.py). Plain SVG, no library. ───
const VIZ = {
  daily: {{ eng.daily | tojson }},
  weekly: {{ eng.weekly | tojson }},
  curves: {{ eng.curves | tojson }},
};
const VIZ_C = {s1:'#3987e5', s2:'#d95926', s3:'#199e70', s4:'#c98500', muted:'#4a4a52'};
const NS = "http://www.w3.org/2000/svg";   // double-quoted: the inline-script lint strips //… as a comment
function svgEl(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function niceMax(v) {
  if (v <= 0) return 4;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) { if (m * p >= v) return m * p; }
  return 10 * p;
}
// Gridline count whose step is a whole number (50 → 5 lines of 10, 20 → 4 of 5, 4 → 4 of 1).
function divisions(ymax) { return [4, 5, 2, 1].find(d => Number.isInteger(ymax / d)) || 4; }
function fmtDay(s) {
  const d = new Date(s + 'T12:00:00');
  return d.toLocaleDateString('en-US', {month: 'short', day: 'numeric'});
}
function mkTip(plot) {
  let tip = plot.querySelector('.viz-tip');
  if (!tip) { tip = document.createElement('div'); tip.className = 'viz-tip'; plot.appendChild(tip); }
  return tip;
}
function fillTip(tip, title, rows) {
  tip.textContent = '';
  const t = document.createElement('div'); t.className = 't'; t.textContent = title; tip.appendChild(t);
  for (const r of rows) {
    const row = document.createElement('div'); row.className = 'r';
    const key = document.createElement('i'); key.style.background = r.color; row.appendChild(key);
    const v = document.createElement('b'); v.textContent = r.value; row.appendChild(v);
    const n = document.createElement('span'); n.textContent = r.name; row.appendChild(n);
    tip.appendChild(row);
  }
}
function placeTip(tip, plot, x, y) {
  const w = plot.clientWidth, tw = tip.offsetWidth || 140;
  tip.style.left = (x + 14 + tw > w ? x - tw - 10 : x + 14) + 'px';
  tip.style.top = Math.max(0, y - 10) + 'px';
  tip.style.display = 'block';
}
function legend(card, items, shape) {
  const lg = card.querySelector('.viz-legend'); lg.textContent = '';
  for (const it of items) {
    const sp = document.createElement('span');
    const i = document.createElement('i'); i.style.background = it.color; if (shape === 'rect') i.className = 'rect';
    sp.appendChild(i); sp.appendChild(document.createTextNode(it.name)); lg.appendChild(sp);
  }
}
function tableView(card, head, rows) {
  const wrap = card.querySelector('.viz-table'); wrap.textContent = '';
  const tb = document.createElement('table');
  const tr = document.createElement('tr');
  for (const h of head) { const th = document.createElement('th'); th.textContent = h; tr.appendChild(th); }
  tb.appendChild(tr);
  for (const r of rows) {
    const trr = document.createElement('tr');
    for (const c of r) { const td = document.createElement('td'); td.textContent = c; trr.appendChild(td); }
    tb.appendChild(trr);
  }
  wrap.appendChild(tb);
}
function vizToggle(id) {
  const card = document.getElementById(id); card.classList.toggle('tbl');
  card.querySelector('.viz-tbtn').textContent = card.classList.contains('tbl') ? 'chart' : 'table';
}
function emptyCard(card, msg) {
  const plot = card.querySelector('.viz-plot'); plot.textContent = '';
  const d = document.createElement('div'); d.className = 'viz-empty'; d.textContent = msg; plot.appendChild(d);
  card.querySelector('.viz-legend').textContent = '';
}

// Multi-series line chart: xs = category labels, series = [{name,color,values,muted,endLabel}].
function lineChart(card, xs, series, opts) {
  const plot = card.querySelector('.viz-plot'); plot.textContent = '';
  if (!xs.length) return emptyCard(card, 'no data yet');
  const W = Math.max(320, plot.clientWidth), H = opts.height || 220;
  const L = 34, R = 44, T = 10, B = 26, pw = W - L - R, ph = H - T - B;
  const ymax = opts.ymax || niceMax(Math.max(1, ...series.flatMap(s => s.values.filter(v => v != null))));
  const x = i => L + (xs.length === 1 ? pw / 2 : i * pw / (xs.length - 1));
  const y = v => T + ph - (v / ymax) * ph;
  const svg = svgEl('svg', {viewBox: `0 0 ${W} ${H}`, width: W, height: H}, plot);
  const nd = opts.ymax ? 4 : divisions(ymax);
  for (let g = 0; g <= nd; g++) {
    const yy = T + ph * g / nd, val = ymax * (nd - g) / nd;
    svgEl('line', {x1: L, x2: L + pw, y1: yy, y2: yy, class: g === nd ? 'axis' : 'grid'}, svg);
    const t = svgEl('text', {x: L - 6, y: yy + 3, 'text-anchor': 'end'}, svg);
    t.textContent = opts.yFmt ? opts.yFmt(val) : Math.round(val);
  }
  const step = Math.max(1, Math.ceil(xs.length / (opts.xTicks || 8)));
  xs.forEach((lab, i) => {
    if (i % step !== 0 && i !== xs.length - 1) return;
    const t = svgEl('text', {x: x(i), y: H - 8, 'text-anchor': i === 0 ? 'start' : i === xs.length - 1 ? 'end' : 'middle'}, svg);
    t.textContent = opts.xFmt ? opts.xFmt(lab) : lab;
  });
  const ends = [];
  for (const s of series) {
    let d = '';
    s.values.forEach((v, i) => { if (v == null) return; d += (d ? ' L' : 'M') + x(i).toFixed(1) + ' ' + y(v).toFixed(1); });
    if (!d) continue;
    svgEl('path', {d, class: 'ln', stroke: s.color, opacity: s.muted ? 0.9 : 1}, svg);
    let last = s.values.length - 1; while (last >= 0 && s.values[last] == null) last--;
    if (last >= 0 && !s.muted) {
      svgEl('circle', {cx: x(last), cy: y(s.values[last]), r: 4, fill: s.color, class: 'mk'}, svg);
      ends.push({y: y(s.values[last]), x: x(last), v: s.values[last], s});
    }
  }
  // Selective direct labels: the endpoint of each coloured series, skipped where they'd collide.
  ends.sort((a, b) => a.y - b.y);
  let lastY = -99;
  for (const e of ends) {
    if (e.y - lastY < 12) continue;
    const t = svgEl('text', {x: e.x + 8, y: e.y + 4, class: 'endlbl'}, svg);
    t.textContent = opts.yFmt ? opts.yFmt(e.v) : e.v; lastY = e.y;
  }
  // Crosshair + tooltip listing every series at the nearest X.
  const xh = svgEl('line', {x1: 0, x2: 0, y1: T, y2: T + ph, class: 'xh', style: 'display:none'}, svg);
  const dots = series.map(s => svgEl('circle', {r: 4, fill: s.color, class: 'mk', style: 'display:none'}, svg));
  const hit = svgEl('rect', {x: L, y: T, width: pw, height: ph, class: 'hit'}, svg);
  const tip = mkTip(plot);
  hit.addEventListener('pointermove', ev => {
    const rect = svg.getBoundingClientRect(), sx = W / rect.width;
    const px = (ev.clientX - rect.left) * sx;
    const i = Math.max(0, Math.min(xs.length - 1, Math.round((px - L) / (pw / Math.max(1, xs.length - 1)))));
    xh.setAttribute('x1', x(i)); xh.setAttribute('x2', x(i)); xh.style.display = '';
    series.forEach((s, k) => {
      const v = s.values[i];
      if (v == null) { dots[k].style.display = 'none'; return; }
      dots[k].setAttribute('cx', x(i)); dots[k].setAttribute('cy', y(v)); dots[k].style.display = '';
    });
    fillTip(tip, opts.xFmt ? opts.xFmt(xs[i]) : xs[i],
      series.map(s => ({name: s.name, color: s.color, value: s.values[i] == null ? '—' : (opts.yFmt ? opts.yFmt(s.values[i]) : s.values[i])})));
    placeTip(tip, plot, (ev.clientX - rect.left), (ev.clientY - rect.top));
  });
  hit.addEventListener('pointerleave', () => { tip.style.display = 'none'; xh.style.display = 'none'; dots.forEach(d => d.style.display = 'none'); });
  legend(card, series.map(s => ({name: s.name, color: s.color})), 'line');
  tableView(card, [opts.xHead || ''].concat(series.map(s => s.name)),
    xs.map((lab, i) => [opts.xFmt ? opts.xFmt(lab) : lab].concat(series.map(s => s.values[i] == null ? '—' : (opts.yFmt ? opts.yFmt(s.values[i]) : s.values[i])))));
}

// Stacked column chart: xs = category labels, series = [{name,color,values}] bottom-up.
function stackedBars(card, xs, series, opts) {
  const plot = card.querySelector('.viz-plot'); plot.textContent = '';
  if (!xs.length) return emptyCard(card, 'no data yet');
  const W = Math.max(320, plot.clientWidth), H = opts.height || 220;
  const L = 34, R = 12, T = 10, B = 26, pw = W - L - R, ph = H - T - B;
  const totals = xs.map((_, i) => series.reduce((a, s) => a + (s.values[i] || 0), 0));
  const ymax = niceMax(Math.max(1, ...totals));
  const slot = pw / xs.length, bw = Math.min(24, slot * 0.6);
  const y = v => T + ph - (v / ymax) * ph;
  const svg = svgEl('svg', {viewBox: `0 0 ${W} ${H}`, width: W, height: H}, plot);
  const nd = divisions(ymax);
  for (let g = 0; g <= nd; g++) {
    const yy = T + ph * g / nd;
    svgEl('line', {x1: L, x2: L + pw, y1: yy, y2: yy, class: g === nd ? 'axis' : 'grid'}, svg);
    const t = svgEl('text', {x: L - 6, y: yy + 3, 'text-anchor': 'end'}, svg); t.textContent = Math.round(ymax * (nd - g) / nd);
  }
  const tip = mkTip(plot);
  xs.forEach((lab, i) => {
    const cx = L + slot * i + slot / 2, x0 = cx - bw / 2;
    let acc = 0, topIdx = -1;
    series.forEach((s, k) => { if (s.values[i] > 0) topIdx = k; });
    series.forEach((s, k) => {
      const v = s.values[i] || 0; if (v <= 0) return;
      const y1 = y(acc + v), y0 = y(acc);
      // 2px surface gap between stacked segments; 4px rounded cap on the top segment only.
      const gap = k === 0 ? 0 : 2, hgt = Math.max(0, y0 - y1 - gap);
      const op = (opts.partial && opts.partial[i]) ? 0.45 : 1;   // the current week is still filling
      if (k === topIdx && hgt >= 4) {
        const r = 4, xa = x0, xb = x0 + bw, yt = y1, yb = y1 + hgt;
        svgEl('path', {d: `M${xa} ${yb} V${yt + r} Q${xa} ${yt} ${xa + r} ${yt} H${xb - r} Q${xb} ${yt} ${xb} ${yt + r} V${yb} Z`, fill: s.color, opacity: op}, svg);
      } else {
        svgEl('rect', {x: x0, y: y1, width: bw, height: hgt, fill: s.color, opacity: op}, svg);
      }
      acc += v;
    });
    if (i % Math.max(1, Math.ceil(xs.length / 8)) === 0 || i === xs.length - 1) {
      const t = svgEl('text', {x: cx, y: H - 8, 'text-anchor': 'middle'}, svg); t.textContent = opts.xFmt ? opts.xFmt(lab) : lab;
    }
    const hit = svgEl('rect', {x: L + slot * i, y: T, width: slot, height: ph, class: 'barhit'}, svg);
    hit.addEventListener('pointermove', ev => {
      const rect = svg.getBoundingClientRect();
      fillTip(tip, (opts.xFmt ? opts.xFmt(lab) : lab) + ' · ' + totals[i] + ' engaged' + ((opts.partial && opts.partial[i]) ? ' (so far)' : ''),
        series.slice().reverse().map(s => ({name: s.name, color: s.color, value: s.values[i] || 0})));
      placeTip(tip, plot, ev.clientX - rect.left, ev.clientY - rect.top);
    });
    hit.addEventListener('pointerleave', () => { tip.style.display = 'none'; });
  });
  legend(card, series.map(s => ({name: s.name, color: s.color})), 'rect');
  tableView(card, [opts.xHead || ''].concat(series.map(s => s.name)).concat(['total']),
    xs.map((lab, i) => [opts.xFmt ? opts.xFmt(lab) : lab].concat(series.map(s => s.values[i] || 0)).concat([totals[i]])));
}

function sparkline(svg, values, color) {
  svg.textContent = '';
  if (!values.length) return;
  const W = 200, H = 28, max = Math.max(1, ...values);
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); svg.setAttribute('preserveAspectRatio', 'none');
  const x = i => (values.length === 1 ? W / 2 : i * W / (values.length - 1)), y = v => H - 3 - (v / max) * (H - 6);
  let d = ''; values.forEach((v, i) => { d += (d ? ' L' : 'M') + x(i).toFixed(1) + ' ' + y(v).toFixed(1); });
  svgEl('path', {d, fill: 'none', stroke: VIZ_C.muted, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', 'vector-effect': 'non-scaling-stroke'}, svg);
  const n = values.length - 1;
  if (n >= 1) svgEl('path', {d: `M${x(n - 1).toFixed(1)} ${y(values[n - 1]).toFixed(1)} L${x(n).toFixed(1)} ${y(values[n]).toFixed(1)}`, fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linecap': 'round', 'vector-effect': 'non-scaling-stroke'}, svg);
}

function renderViz() {
  const weeks = parseInt(localStorage.getItem('cued_ret_weeks') || '8', 10);
  document.querySelectorAll('#viz-range button').forEach(b => b.classList.toggle('on', parseInt(b.dataset.weeks, 10) === weeks));
  const days = VIZ.daily.slice(-7 * weeks);
  const dailyCard = document.getElementById('viz-daily');
  if (dailyCard) lineChart(dailyCard, days.map(d => d.day), [
    {name: 'engaged', color: VIZ_C.s1, values: days.map(d => d.engaged)},
    {name: 'texted (legacy)', color: VIZ_C.s2, values: days.map(d => d.texted)},
    {name: 'logged something', color: VIZ_C.s3, values: days.map(d => d.core)},
  ], {xFmt: fmtDay, xHead: 'day', xTicks: weeks >= 12 ? 12 : 8});
  const cutoff = days.length ? days[0].day : '9999';
  const wk = VIZ.weekly.filter(w => w.week >= cutoff);   // weeks whose Monday is inside the range
  const weeklyCard = document.getElementById('viz-weekly');
  if (weeklyCard) stackedBars(weeklyCard, wk.map(w => w.week), [
    {name: 'logged something', color: VIZ_C.s1, values: wk.map(w => w.core)},
    {name: 'showed up only', color: VIZ_C.s3, values: wk.map(w => w.pull_only)},
  ], {xFmt: s => 'wk ' + fmtDay(s), xHead: 'week of', partial: wk.map(w => !!w.partial)});
  const curvesCard = document.getElementById('viz-curves');
  if (curvesCard) {
    const curves = VIZ.curves.filter(c => c.users >= 2);
    if (!curves.length) emptyCard(curvesCard, 'no cohort with 2+ users and a full week yet');
    else {
      const maxW = Math.max(...curves.map(c => c.points[c.points.length - 1].week));
      const xs = []; for (let k = 0; k <= maxW; k++) xs.push('W' + k);
      const colours = [VIZ_C.s1, VIZ_C.s2, VIZ_C.s3];
      lineChart(curvesCard, xs, curves.map((c, i) => ({
        name: c.label + ' (' + c.users + ')', color: i < 3 ? colours[i] : VIZ_C.muted, muted: i >= 3,
        values: xs.map((_, k) => { const p = c.points.find(q => q.week === k); return p ? p.rate : null; }),
      })), {ymax: 100, yFmt: v => Math.round(v) + '%', xHead: 'week', xTicks: 9});
    }
  }
  document.querySelectorAll('[data-spark]').forEach(el => {
    const last = VIZ.daily.slice(-14);
    sparkline(el, last.map(d => d[el.dataset.spark]), VIZ_C.s1);
  });
}
document.querySelectorAll('#viz-range button').forEach(b => b.addEventListener('click', () => {
  localStorage.setItem('cued_ret_weeks', b.dataset.weeks); renderViz();
}));
let vizResize; window.addEventListener('resize', () => { clearTimeout(vizResize); vizResize = setTimeout(renderViz, 150); });
// The retention page is display:none until opened, so its plots have no width on load:
// render on first open too.
const _showPage = showPage;
showPage = function(id, btn) { _showPage(id, btn); if (id === 'retention') renderViz(); };
renderViz();
</script>
</body>
</html>
"""
