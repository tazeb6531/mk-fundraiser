"""Fundraiser Lottery Draw — Streamlit app.

Upload Zoom screenshots -> names are read automatically -> choose lottery players
-> seeded, verifiable draw of contribution amounts -> assign helpers -> Excel export.
"""
import base64
import difflib
import hashlib
import html
import io
import json
import os
import random
import re
import time
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

try:  # read ANTHROPIC_API_KEY / APP_PASSWORD from a .env file next to app.py
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

def setting(name, default=""):
    """Read a value from Streamlit Secrets (online) or .env (on your computer)."""
    try:
        return st.secrets[name]
    except Exception:
        return os.getenv(name, default)


# Paste (Ctrl+V) box for screenshots
paste_zone = components.declare_component("paste_zone", path=str(Path(__file__).parent / "paste_zone"))

st.set_page_config(page_title="Fundraiser Draw", page_icon="🎟️", layout="wide")

STATE_FILE = Path(os.getenv("STATE_FILE", "data/state.json"))
MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")

DEFAULT = {
    "event": setting("EVENT_NAME", "Year-end fundraiser"),
    "goal": 10000,
    "tiers": [
        {"Amount": 200, "Count": 2},
        {"Amount": 300, "Count": 2},
        {"Amount": 500, "Count": 2},
        {"Amount": 800, "Count": 2},
        {"Amount": 1000, "Count": 2},
    ],
    "people": [],      # {"Name", "In lottery"}
    "lock": None,      # frozen setup once the draw starts
    "results": [],     # {"Name", "Amount"} in draw order
    "pledges": [],     # {"Helper", "Helping", "Amount"}
    "paid": {},        # name -> bool
    "ver": 0,          # bumps editor keys after programmatic changes
    "n_lottery": 30,   # number of lottery players you set
    "presets": {},     # saved ticket setups: name -> {goal, n_lottery, tiers}
    "logo": "",        # data: URL of the uploaded logo
    "own": {},         # lottery player -> changed amount (only when changed; else drawn is used)
    "helper_cols": 2,  # helper columns shown in the results table
}


# ---------- persistence ----------
# ---------- password → which group (event) ----------
def _slug(x):
    return re.sub(r"[^a-z0-9-]+", "-", str(x or "").strip().lower()).strip("-")[:40]


def _group_passwords():
    """Each group's password opens only that group's data.
    Secrets:  [EVENT_PASSWORDS]  mkdallas = "pw1"   companyx = "pw2"
    or .env:  EVENT_PASSWORDS=mkdallas:pw1,companyx:pw2
    Fallback: one APP_PASSWORD for a single group."""
    groups = {}
    try:
        raw = st.secrets["EVENT_PASSWORDS"]
        groups = {_slug(k): str(v) for k, v in dict(raw).items()}
    except Exception:
        env = os.getenv("EVENT_PASSWORDS", "")
        for part in env.split(","):
            if ":" in part:
                k, v = part.split(":", 1)
                groups[_slug(k)] = v.strip()
    if not groups:
        pw = str(setting("APP_PASSWORD", ""))
        if pw:
            groups = {_slug(setting("DEFAULT_EVENT", "main")) or "main": pw}
    return {k: v for k, v in groups.items() if k and v}


def _login_code(event, pw):
    return event + "." + hashlib.sha256(f"fundraiser|{event}|{pw}".encode()).hexdigest()[:16]


GROUPS = _group_passwords()
if not GROUPS:                                        # no password set at all
    st.session_state.event = _slug(setting("DEFAULT_EVENT", "main")) or "main"
elif not st.session_state.get("event"):
    k = st.query_params.get("k", "")
    ev = k.split(".", 1)[0]
    if ev in GROUPS and k == _login_code(ev, GROUPS[ev]):   # remembered after a refresh
        st.session_state.event = ev
    else:
        st.title("🎟️ Fundraiser draw")
        pw = st.text_input("Password", type="password")
        if pw:
            match = [g for g, p in GROUPS.items() if p == pw]
            if match:
                st.session_state.event = match[0]
                st.query_params["k"] = _login_code(match[0], pw)   # stay logged in on refresh
                st.rerun()
            st.error("Wrong password.")
        st.stop()
EVENT = st.session_state.event


# ---------- storage: online database (Supabase) if set, otherwise a file per event ----------
DB_URL = str(setting("SUPABASE_URL", "")).rstrip("/")
DB_KEY = str(setting("SUPABASE_KEY", ""))
DB_TABLE = "fundraiser_events"


def _db_headers():
    h = {"apikey": DB_KEY, "Content-Type": "application/json"}
    if not DB_KEY.startswith("sb_"):          # old-style (JWT) keys also go in Authorization
        h["Authorization"] = f"Bearer {DB_KEY}"
    return h


def _event_file():
    return STATE_FILE.parent / f"{EVENT}.json"


def store_stamp():
    """Last-saved marker for this event (changes on every save)."""
    if DB_URL:
        import requests
        r = requests.get(f"{DB_URL}/rest/v1/{DB_TABLE}", headers=_db_headers(), timeout=10,
                         params={"id": f"eq.{EVENT}", "select": "updated_at"})
        r.raise_for_status()
        rows = r.json()
        return rows[0]["updated_at"] if rows else ""
    try:
        return str(_event_file().stat().st_mtime_ns)
    except OSError:
        return ""


def load_state():
    data = None
    if DB_URL:
        import requests
        r = requests.get(f"{DB_URL}/rest/v1/{DB_TABLE}", headers=_db_headers(), timeout=10,
                         params={"id": f"eq.{EVENT}", "select": "data"})
        r.raise_for_status()
        rows = r.json()
        data = rows[0]["data"] if rows else None
    else:
        try:
            data = json.loads(_event_file().read_text())
        except Exception:
            data = None
    return {**json.loads(json.dumps(DEFAULT)), **(data or {})}


def save():
    data = st.session_state.S
    if DB_URL:
        import datetime
        import requests
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for attempt in range(3):
            try:
                r = requests.post(f"{DB_URL}/rest/v1/{DB_TABLE}", timeout=15,
                                  headers={**_db_headers(), "Prefer": "resolution=merge-duplicates"},
                                  json={"id": EVENT, "data": data, "updated_at": stamp})
                r.raise_for_status()
                st.session_state.S_stamp = stamp
                return
            except Exception as e:
                err = e
        st.error(f"⚠️ Could not save to the database: {err}. Your last change may not be saved — try again.")
    else:
        f = _event_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, indent=1))
        st.session_state.S_stamp = store_stamp()


# Every browser reloads the latest saved data, so one browser never overwrites another's changes
try:
    _stamp = store_stamp()
    if (st.session_state.get("S_event") != EVENT or "S" not in st.session_state
            or st.session_state.get("S_stamp") != _stamp):
        st.session_state.S = load_state()
        st.session_state.S_stamp = _stamp
        st.session_state.S_event = EVENT
except Exception as e:
    st.error(f"⚠️ Cannot reach the database ({e}). Check SUPABASE_URL / SUPABASE_KEY in Secrets, "
             "or refresh the page.")
    st.stop()
S = st.session_state.S
for _k, _v in DEFAULT.items():  # older saved data may miss newer settings
    if _k not in S:
        S[_k] = json.loads(json.dumps(_v))
if not S["logo"]:  # a logo.png / logo.jpg uploaded to GitHub next to app.py is used automatically
    for _f in ("logo.png", "logo.jpg", "logo.jpeg", "logo.webp"):
        _p = Path(__file__).parent / _f
        if _p.exists():
            _mt = "image/jpeg" if _f.endswith(("jpg", "jpeg")) else f"image/{_f.rsplit('.', 1)[1]}"
            S["logo"] = f"data:{_mt};base64," + base64.b64encode(_p.read_bytes()).decode()
            break
S["tiers"] = [t for t in S["tiers"] if int(t.get("Amount") or 0) > 0]  # no $0 tickets
_drawn = {r["Name"]: r["Amount"] for r in S["results"]}
S["own"] = {k: v for k, v in S["own"].items() if _drawn.get(k) is not None and v != _drawn[k]}
for _t in S["tiers"]:
    _t.setdefault("Keep", False)
S["tiers"] = sorted(S["tiers"], key=lambda t: (int(t.get("Count") or 0) == 0, int(t["Amount"])))


def bump():
    S["ver"] += 1
    save()


def money(v):
    v = int(v or 0)
    return "Free pass" if v == 0 else f"${v:,}"


# ---------- screenshot reading ----------
JUNK = {
    "participants", "mute", "unmute", "mute all", "unmute all", "invite", "more",
    "host", "co-host", "me", "raise hand", "waiting room", "in the meeting",
    "chat", "share screen", "record", "reactions", "leave", "end", "view",
    "search", "stop video", "start video", "security", "apps", "whiteboards",
}


def clean_name(s):
    s = re.sub(r"\((host|co-host|me|guest)[^)]*\)", "", s, flags=re.I)
    s = re.sub(r"[^\w\s.'\-ሀ-፿]", " ", s)  # keep Latin + Ge'ez letters
    return re.sub(r"\s+", " ", s).strip(" .-")


def get_api_key():
    try:
        return st.secrets["ANTHROPIC_API_KEY"]
    except Exception:
        return os.getenv("ANTHROPIC_API_KEY", "")


def read_with_claude(img_bytes, media_type):
    import anthropic

    client = anthropic.Anthropic(api_key=get_api_key())
    prompt = (
        "This is a screenshot from a Zoom meeting (participant panel or gallery view). "
        "List every participant's display name exactly as written, including names in "
        "Amharic/Ge'ez script. Drop labels like (Host), (me), (Co-host) and any buttons or "
        "menu text. Reply with ONLY a JSON array of strings."
    )
    msg = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                             "data": base64.b64encode(img_bytes).decode()}},
                {"type": "text", "text": prompt},
            ],
        }],
    )
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    m = re.search(r"\[.*\]", text, re.S)
    return [clean_name(n) for n in json.loads(m.group(0))] if m else []


def _key(name):
    """Normalize a name for comparison: lowercase, no punctuation or extra spaces."""
    return re.sub(r"[^\wሀ-፿]+", " ", name.lower()).strip()


def merge_names(names, cutoff=0.88):
    """Add only new people. Skips exact repeats and near-identical spellings."""
    known = [_key(p["Name"]) for p in S["people"]]
    added, skipped = [], []
    for n in names:
        k = _key(n)
        if not k:
            continue
        match = difflib.get_close_matches(k, known, n=1, cutoff=cutoff)
        if match:
            skipped.append((n, S["people"][known.index(match[0])]["Name"]))
            continue
        S["people"].append({"Name": n, "In lottery": False})
        known.append(k)
        added.append(n)
    bump()
    st.session_state.skipped = skipped
    return len(added)


# ---------- draw logic ----------
def lottery_names():
    return [p["Name"] for p in S["people"] if p.get("In lottery")]


def ticket_list(tiers):
    t = []
    for row in tiers:
        t += [int(row["Amount"] or 0)] * int(row["Count"] or 0)
    return sorted(t, reverse=True)


def fingerprint(tiers, players):
    blob = json.dumps({"t": ticket_list(tiers), "p": sorted(players)})
    return hashlib.sha256(blob.encode()).hexdigest()[:12].upper()


def suggest_counts(amounts, n, goal):
    """Share n tickets over the user's own amounts (never adds or changes an amount).
    - every amount is used at least once (when there are enough players)
    - total = goal if possible, else the smallest total just above the goal,
      else (goal out of reach) the highest possible total
    - counts as even as possible
    Returns (rows [(amount, count)], total) or (None, None)."""
    from math import gcd
    amts = sorted({int(a) for a in amounts if a is not None and int(a) > 0})
    if not amts or n <= 0:
        return None, None
    base = 1 if n >= len(amts) else 0          # give each amount one ticket first
    n2 = n - base * len(amts)
    g = 0
    for a in amts:
        g = gcd(g, a)
    units = [a // g for a in amts]
    target = n2 / len(amts)
    states = {(0, 0): (0.0, ())}                 # (tickets, total units) -> (unevenness, counts)
    for u in units:
        nxt = {}
        for (cnt, tot), (cost, counts) in states.items():
            for c in range(0, n2 - cnt + 1):
                key = (cnt + c, tot + u * c)
                cand = (cost + (c - target) ** 2, counts + (c,))
                if key not in nxt or cand[0] < nxt[key][0]:
                    nxt[key] = cand
        states = nxt
        if len(states) > 600000:
            return None, None
    finals = {tot: v for (cnt, tot), v in states.items() if cnt == n2}
    if not finals:
        return None, None
    extra = goal - base * sum(amts)              # what the extra tickets must add
    totals = sorted(finals)
    above = [t for t in totals if t * g >= extra]
    pick = above[0] if above else totals[-1]
    counts = [c + base for c in finals[pick][1]]
    return list(zip(amts, counts)), base * sum(amts) + pick * g


def sort_tiers(tiers):
    """Merge rows with the same amount and sort small → large.
    A new row with no count yet stays at the bottom until its count is typed."""
    merged, keep, pending = {}, {}, []
    for t in tiers:
        if t["Count"] > 0:
            merged[t["Amount"]] = merged.get(t["Amount"], 0) + t["Count"]
            keep[t["Amount"]] = keep.get(t["Amount"], False) or bool(t.get("Keep"))
        else:
            pending.append({"Amount": t["Amount"], "Count": 0, "Keep": bool(t.get("Keep"))})
    rows = [{"Amount": a, "Count": c, "Keep": keep[a]} for a, c in sorted(merged.items())]
    return rows + [t for t in pending if t["Amount"] not in merged]


def people_summary():
    n_all, n_lot = len(S["people"]), len(lottery_names())
    a, b, c = st.columns(3)
    a.metric("Total participants", n_all)
    b.metric("Lottery players", n_lot)
    c.metric("Supporters (not in lottery)", n_all - n_lot)


def big_ticket(num, name, amount, spinning=False):
    return f"""
<div style="background:#8e1238;border-radius:14px;padding:28px 12px;display:grid;place-items:center">
 <div style="background:#ffd447;color:#17121a;border-radius:10px;padding:28px;width:min(100%,640px);
      text-align:center;opacity:{0.8 if spinning else 1}">
  {f'<img src="{S["logo"]}" style="height:56px;margin-bottom:8px;border-radius:6px">' if S.get("logo") else ""}
  <div style="font-size:15px;font-weight:600">{html.escape(num)}</div>
  <div style="font-size:clamp(22px,4vw,36px);font-weight:700;margin:8px 0">{html.escape(name)}</div>
  <div style="font-size:clamp(52px,9vw,100px);font-weight:800;line-height:1">{html.escape(amount)}</div>
 </div>
</div>"""


# ---------- sidebar ----------
with st.sidebar:
    st.caption("Saved online ✓" if DB_URL else "Saved on this computer")
    if S["logo"]:
        st.image(S["logo"], width=120)
    else:
        st.header("🎟️ Fundraiser draw")
    with st.expander("🖼️ Logo"):
        logo = st.file_uploader("Upload logo", type=["png", "jpg", "jpeg", "webp"], key=f"logo{S['ver']}",
                                label_visibility="collapsed")
        if logo:
            S["logo"] = f"data:{logo.type};base64," + base64.b64encode(logo.getvalue()).decode()
            bump()
            st.rerun()
        if S["logo"] and st.button("Remove logo"):
            S["logo"] = ""
            bump()
            st.rerun()
    ev = st.text_input("Event name", S["event"])
    goal = st.number_input("Goal ($)", min_value=0, step=500, value=int(S["goal"]),
                           disabled=bool(S["lock"]))
    if ev != S["event"] or goal != S["goal"]:
        S["event"], S["goal"] = ev, int(goal)
        save()
    n_lot = len(lottery_names())
    st.metric("Participants", len(S["people"]))
    st.metric("Lottery players / supporters", f"{n_lot} / {len(S['people']) - n_lot}")
    st.divider()
    if st.checkbox("Show reset options"):
        if st.button("Reset draw only (keep names)"):
            S.update(lock=None, results=[], pledges=[], paid={}, own={})
            st.session_state.pop("spin", None)
            bump()
            st.rerun()
        if st.button("Start over (delete everything)", type="primary"):
            st.session_state.S = json.loads(json.dumps(DEFAULT))
            st.session_state.S["ver"] = S["ver"] + 1
            S = st.session_state.S
            save()
            st.rerun()

_logo = f'<img src="{S["logo"]}" style="height:72px;width:72px;object-fit:contain">' if S["logo"] else ""
st.markdown(f'''<div style="display:flex;align-items:center;gap:20px;background:#fff;border:1px solid #dbe4f3;
  border-left:8px solid #0b4ea2;border-radius:14px;padding:16px 26px;margin:0 0 14px;
  box-shadow:0 4px 18px rgba(11,78,162,.12)">{_logo}
  <div style="color:#0b4ea2;font-size:clamp(26px,3.4vw,42px);font-weight:800;line-height:1.1;
       letter-spacing:.2px">{html.escape(S["event"])}</div></div>''', unsafe_allow_html=True)
locked = bool(S["lock"])
tab1, tab2, tab3 = st.tabs(["Participants", "Tickets", "Live draw"])

# ---------- 1. participants ----------
with tab1:
    shots = []
    if True:  # also during the draw: new names are added as supporters
        st.markdown("**Paste Zoom screenshots** (Ctrl+V)")
        val = paste_zone(key=f"paste{S['ver']}", default=None)
        for i, src in enumerate((val or {}).get("images", [])):
            head, _, data = src.partition(",")
            mt = head.split(":")[1].split(";")[0] if ":" in head else "image/png"
            shots.append((f"screenshot {i + 1}", base64.b64decode(data), mt))
        if st.button("Read", disabled=not shots, type="primary"):
            if not get_api_key():
                st.error("ANTHROPIC_API_KEY is missing. Add it to the .env file and restart the app.")
            else:
                found, errors = [], []
                with st.spinner("Reading names…"):
                    for name, b, mt in shots:
                        try:
                            found += read_with_claude(b, mt)
                        except Exception as e:
                            errors.append("The API key in .env was rejected." if "401" in str(e)
                                          else f"{name}: {e}")
                            if "401" in str(e):
                                break
                for e in errors:
                    st.error(e)
                if found:
                    added = merge_names(found)
                    skipped = st.session_state.pop("skipped", [])
                    st.session_state.toasts = [f"✅ Added {added} new name(s)"] + (
                        [f"Skipped {len(skipped)} already listed: " + ", ".join(n for n, _ in skipped)]
                        if skipped else [])
                    st.rerun()
                elif not errors:
                    st.warning("No names found. Try a clearer screenshot of the Participants panel.")
    for t in st.session_state.pop("toasts", []):
        st.toast(t)

    st.subheader("Participant list")
    people_summary()
    st.caption("Tick **In lottery** for each lottery player. Everyone not ticked is a supporter.")
    if not locked:
        df = pd.DataFrame(S["people"], columns=["Name", "In lottery"])
        edited = st.data_editor(
            df, num_rows="dynamic", width="stretch", key=f"ppl{S['ver']}",
            column_config={"In lottery": st.column_config.CheckboxColumn(default=False)})
        rows = []
        for r in edited.to_dict("records"):
            name = str(r.get("Name") or "").strip()
            if name and name.lower() != "nan":
                rows.append({"Name": name, "In lottery": bool(r.get("In lottery") is True)})
        if rows != S["people"]:
            S["people"] = rows
            bump()
            st.rerun()
    else:
        lot = [p for p in S["people"] if p.get("In lottery")]
        st.info("The draw has started, so lottery players are fixed: " + ", ".join(p["Name"] for p in lot)
                + ".  \nYou can still add supporters / helpers below (add a row at the bottom).")
        sup = pd.DataFrame([{"Name": p["Name"]} for p in S["people"] if not p.get("In lottery")],
                           columns=["Name"])
        ed_s = st.data_editor(sup, num_rows="dynamic", width="stretch", key=f"sup{S['ver']}",
                              column_config={"Name": st.column_config.TextColumn("Supporter / helper name")})
        lot_names = {p["Name"].lower() for p in lot}
        new_sup, seen = [], set()
        for r in ed_s.to_dict("records"):
            n = str(r.get("Name") or "").strip()
            if n and n.lower() != "nan" and n.lower() not in lot_names and n.lower() not in seen:
                new_sup.append({"Name": n, "In lottery": False})
                seen.add(n.lower())
        if lot + new_sup != S["people"]:
            S["people"] = lot + new_sup
            bump()
            st.rerun()

# ---------- 2. tickets ----------
with tab2:
    people_summary()
    n_lot = len(lottery_names())
    st.markdown(f"**Goal: \\${S['goal']:,}** — give each of the **{n_lot} lottery players** one amount.")

    tdf = pd.DataFrame(S["tiers"], columns=["Amount", "Count", "Keep"])
    tdf["Keep"] = tdf["Keep"].fillna(False).astype(bool)
    tdf["Subtotal"] = tdf["Amount"].fillna(0) * tdf["Count"].fillna(0)
    ed = st.data_editor(tdf, num_rows="dynamic", disabled=["Subtotal"] if not locked else True,
                        key=f"tiers{S['ver']}", width="stretch", column_config={
                            "Amount": st.column_config.NumberColumn("Amount ($)", min_value=1, step=50,
                                                                    format="$%d"),
                            "Count": st.column_config.NumberColumn("Number of lottery players",
                                                                   min_value=0, step=1),
                            "Keep": st.column_config.CheckboxColumn(
                                "Keep", help="Tick to keep this row's number when you press Spread"),
                            "Subtotal": st.column_config.NumberColumn("Subtotal", format="$%d")})
    tiers = sort_tiers([{"Amount": int(r["Amount"] or 0), "Count": int(r["Count"] or 0),
                         "Keep": r.get("Keep") is True}
                        for r in ed[["Amount", "Count", "Keep"]].to_dict("records")
                        if r["Amount"] == r["Amount"] and r["Amount"] and int(r["Amount"]) > 0])
    if tiers != S["tiers"] and not locked:
        S["tiers"] = tiers
        bump()
        st.rerun()

    tk = ticket_list(S["tiers"])
    total = sum(tk)
    st.dataframe(pd.DataFrame([{"Amount": "TOTAL", "Number of lottery players": len(tk), "Subtotal": total}]),
                 hide_index=True, width="stretch",
                 column_config={"Subtotal": st.column_config.NumberColumn("Subtotal", format="$%d")})

    ok_count, ok_total = len(tk) == n_lot and n_lot > 0, total == S["goal"]
    ok_tick = True  # lottery players come straight from the ticked names
    line = (f"Tickets: **{len(tk)}** · Lottery players: **{n_lot}** {'✓' if ok_count else ''}   ·   "
            f"Tickets total: **\\${total:,}** · Goal: \\${S['goal']:,} {'✓' if ok_total else ''}")
    if ok_count and ok_total:
        st.success(line)
    else:
        notes = []
        if len(tk) > n_lot:
            notes.append(f"{len(tk) - n_lot} ticket(s) will stay on the wheel unused")
        elif len(tk) < n_lot:
            notes.append(f"{n_lot - len(tk)} player(s) will have no ticket left to spin")
        if not ok_total:
            notes.append("the tickets total is different from the goal")
        st.info(line + "  \nNote: " + "; ".join(notes) + ". The draw can still start.")
    if n_lot and not locked:
        if st.button("Spread the tickets for me"):
            kept = {t["Amount"]: t["Count"] for t in S["tiers"] if t.get("Keep")}
            free = [t["Amount"] for t in S["tiers"] if not t.get("Keep")]
            n_free = n_lot - sum(kept.values())
            goal_free = S["goal"] - sum(a * c for a, c in kept.items())
            if n_free < 0:
                st.warning(f"The kept rows already use {sum(kept.values())} players — more than the "
                           f"{n_lot} lottery players. Lower a kept number or untick Keep.")
                sol = None
            elif n_free == 0 or not free:
                sol, tot = [], 0
            else:
                sol, tot = suggest_counts(free, n_free, goal_free)
            if sol is not None and (sol or n_free == 0 or not free):
                cnt = {**dict(sol), **kept}
                S["tiers"] = [{"Amount": t["Amount"], "Count": cnt.get(t["Amount"], 0), "Keep": bool(t.get("Keep"))}
                              for t in sorted(S["tiers"], key=lambda t: t["Amount"])]
                tot = sum(t["Amount"] * t["Count"] for t in S["tiers"])
                diff = tot - S["goal"]
                if diff > 0:
                    st.session_state.fixnote = (f"Exact goal not possible with your amounts — closest is "
                                                f"\\${tot:,} (\\${diff:,} above the goal).")
                elif diff < 0:
                    st.session_state.fixnote = (f"Your amounts can reach at most \\${tot:,} with {n_lot} players "
                                                f"(\\${-diff:,} below the goal). Lower the goal or add a larger amount.")
                bump()
                st.rerun()
            if n_free >= 0:
                st.warning("Add at least one amount first.")
    if st.session_state.get("fixnote"):
        st.info(st.session_state.pop("fixnote"))

    if st.button("💾 Save", type="primary", disabled=locked):
        save()
        st.toast("✅ Tickets saved")

# ---------- 3. live draw ----------
WHEEL_COLORS = ["#8e1238", "#ffd447", "#1f6f8b", "#e07a2f", "#3c9d5d", "#6a3d9a", "#c2185b", "#2a9d8f"]


def wheel_html(tickets, target, name, amount, animate, logo, show_result=True):
    """Spinning wheel: one slice per ticket; lands on slice `target` after 5 s."""
    amounts = sorted(set(tickets))
    color = {a: WHEEL_COLORS[i % len(WHEEL_COLORS)] for i, a in enumerate(amounts)}
    data = json.dumps({"t": tickets, "target": target, "animate": animate, "showResult": show_result,
                       "colors": [color[a] for a in tickets]})
    name_js, amount_js = json.dumps(name), json.dumps(money(amount))
    logo_tag = f'<img id="logo" src="{logo}">' if logo else ""
    return f"""
<div style="display:flex;flex-direction:column;align-items:center;font-family:'Source Sans Pro',sans-serif">
 <div style="position:relative;width:440px;height:440px">
  <div style="position:absolute;left:50%;top:-6px;transform:translateX(-50%);z-index:3;width:0;height:0;
       border-left:20px solid transparent;border-right:20px solid transparent;border-top:38px solid #17121a"></div>
  <canvas id="w" width="880" height="880" style="width:440px;height:440px;border-radius:50%;
       box-shadow:0 8px 24px #0004"></canvas>
  <div style="position:absolute;inset:0;display:grid;place-items:center;pointer-events:none">
   <div style="width:90px;height:90px;border-radius:50%;background:#fff;display:grid;place-items:center;
        box-shadow:0 2px 8px #0003;overflow:hidden">{logo_tag or '🎟️'}</div></div>
 </div>
 <div id="res" style="margin-top:18px;text-align:center;min-height:96px;background:#fff;border-radius:14px;
      padding:10px 28px;box-shadow:0 2px 10px #0002;min-width:260px">
  <div id="nm" style="font-size:30px;font-weight:700;color:#17121a"></div>
  <div id="am" style="font-size:56px;font-weight:800;color:#8e1238;line-height:1.1"></div>
 </div>
</div>
<style>#logo{{width:80px;height:80px;object-fit:contain}} body{{margin:0}}</style>
<script>
const D = {data}, n = D.t.length, cv = document.getElementById('w'), cx = cv.getContext('2d');
const R = 440, seg = 2 * Math.PI / n;
if (!D.showResult) document.getElementById('res').style.display = 'none';
function draw(rot) {{
  cx.clearRect(0, 0, 880, 880);
  for (let i = 0; i < n; i++) {{
    const a0 = rot + i * seg - Math.PI / 2, a1 = a0 + seg;
    cx.beginPath(); cx.moveTo(R, R); cx.arc(R, R, R - 4, a0, a1); cx.closePath();
    cx.fillStyle = D.colors[i]; cx.fill(); cx.strokeStyle = '#fff'; cx.lineWidth = 4; cx.stroke();
    cx.save(); cx.translate(R, R); cx.rotate(a0 + seg / 2);
    cx.fillStyle = D.colors[i] === '#ffd447' ? '#17121a' : '#fff';
    cx.font = 'bold ' + Math.max(20, Math.min(44, 520 / n + 14)) + 'px sans-serif';
    cx.textAlign = 'right'; cx.textBaseline = 'middle';
    cx.fillText('$' + D.t[i].toLocaleString('en-US'), R - 92, 0); cx.restore();
  }}
}}
// final angle puts the middle of the target slice under the arrow (top)
const finalRot = -(D.target * seg + seg / 2) + 2 * Math.PI * 12;
function show() {{ if (!D.showResult) return; document.getElementById('nm').textContent = {name_js};
                   document.getElementById('am').textContent = {amount_js}; }}
if (!D.animate) {{ draw(finalRot); show(); }}
else {{
  const T = 5000, t0 = performance.now(), ease = x => 1 - Math.pow(1 - x, 4);
  document.getElementById('nm').textContent = {name_js};
  (function step(now) {{
    const x = Math.min(1, (now - t0) / T); draw(finalRot * ease(x));
    if (x < 1) requestAnimationFrame(step); else show();
  }})(t0);
}}
</script>"""


def remaining_tickets():
    left = list(ticket_list(S["lock"]["tiers"]))
    for r in S["results"]:
        if r["Amount"] in left:
            left.remove(r["Amount"])
    return left


def spin_for(name):
    """Called when a name is clicked: start the draw if needed, pick a ticket, remember the spin."""
    if not S["lock"]:
        S["lock"] = {"goal": S["goal"], "tiers": S["tiers"], "players": sorted(lottery_names())}
        S.update(results=[], pledges=[], paid={})
    left = remaining_tickets()
    if not left or any(r["Name"] == name for r in S["results"]):
        return
    order = left[:]
    random.SystemRandom().shuffle(order)               # slice order on the wheel
    target = random.SystemRandom().randrange(len(order))  # the winning slice
    S["results"].append({"Name": name, "Amount": order[target]})
    st.session_state.spin = {"t": order, "target": target, "name": name, "amount": order[target],
                             "animate": True}
    bump()


def build_report():
    """Excel report: results with helpers + TOTAL row + summary, plus helpers and participants sheets."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    by_player = {}
    for p in S["pledges"]:
        by_player.setdefault(p["Helping"], []).append(p)
    n_h = max([len(v) for v in by_player.values()] + [1])
    rows = []
    for r in S["results"]:
        own = int(S["own"].get(r["Name"], r["Amount"]) or 0)
        hs = by_player.get(r["Name"], [])
        row = {"Lottery player": r["Name"], "Drawn": r["Amount"],
               "Changed amount": S["own"].get(r["Name"]), "Player gives": own}
        for k in range(n_h):
            row[f"Helper {k + 1}"] = hs[k]["Helper"] if k < len(hs) else ""
            row[f"Amount {k + 1}"] = hs[k]["Amount"] if k < len(hs) else None
        helped = sum(int(h["Amount"] or 0) for h in hs)
        row.update({"Helpers total": helped, "Total raised": own + helped,
                    "Paid": "Yes" if S["paid"].get(r["Name"]) else "No"})
        rows.append(row)
    df = pd.DataFrame(rows)
    money_cols = ["Drawn", "Changed amount", "Player gives", "Helpers total", "Total raised"] + [f"Amount {k + 1}" for k in range(n_h)]
    total = {c: "" for c in df.columns}
    total["Lottery player"] = "TOTAL"
    for c in money_cols:
        total[c] = int(pd.to_numeric(df[c], errors="coerce").fillna(0).sum()) if len(df) else 0
    total["Changed amount"] = ""
    total["Paid"] = f'{sum(1 for r in S["results"] if S["paid"].get(r["Name"]))} of {len(S["results"])}'
    df = pd.concat([df, pd.DataFrame([total])], ignore_index=True)

    goal = (S["lock"] or {}).get("goal", S["goal"])
    raised = total["Total raised"] if len(rows) else 0
    paid_amt = sum(r["Total raised"] for r in rows if r["Paid"] == "Yes")
    n_paid = sum(1 for r in rows if r["Paid"] == "Yes")
    # (label, value, kind) — kind: money / pct / count
    summary = [("Goal", goal, "money"),
               ("Drawn total (wheel)", total.get("Drawn", 0) if rows else 0, "money"),
               ("Players give", total.get("Player gives", 0) if rows else 0, "money"),
               ("Helpers give", total.get("Helpers total", 0) if rows else 0, "money"),
               ("Total raised", raised, "money"),
               ("Remaining to goal", max(0, goal - raised), "money"),
               ("Above goal", max(0, raised - goal), "money"),
               ("% of goal", (raised / goal) if goal else 0, "pct"),
               ("Paid so far", paid_amt, "money"),
               ("Not yet paid", raised - paid_amt, "money"),
               ("People paid", f"{n_paid} of {len(rows)}", "text"),
               ("Lottery players drawn", len(rows), "count"),
               ("Helpers (entries)", len(S["pledges"]), "count"),
               ("Total participants", len(S["people"]), "count")]

    # helpers grouped by lottery player, with a subtotal per player
    order = [r["Name"] for r in S["results"]]
    grouped = []
    for name in order:
        hs = by_player.get(name, [])
        for h in hs:
            grouped.append(("" if grouped and grouped[-1][0] in (name, "") and grouped[-1][3] == name else name,
                            h["Helper"], int(h["Amount"] or 0), name))
        if hs:
            grouped.append(("", f"Subtotal for {name}", sum(int(h["Amount"] or 0) for h in hs), name))

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, sheet_name="Report", index=False, startrow=2)
        pd.DataFrame([{"Name": p["Name"], "Role": "Lottery" if p.get("In lottery") else "Supporter"}
                      for p in S["people"]]).to_excel(xw, sheet_name="Participants", index=False)
        ws = xw.sheets["Report"]
        ws["A1"] = S["event"]
        ws["A1"].font = Font(size=16, bold=True, color="0B4EA2")
        blue, bold_w = PatternFill("solid", fgColor="0B4EA2"), Font(bold=True, color="FFFFFF")
        light = PatternFill("solid", fgColor="DBE4F3")
        money = '"$"#,##0'
        for c in ws[3]:
            c.fill, c.font = blue, bold_w
        tot_row = 3 + len(df)
        for c in ws[tot_row]:
            c.font, c.fill = Font(bold=True), light
        idx = {name: i + 1 for i, name in enumerate(df.columns)}
        for name in money_cols:
            col = get_column_letter(idx[name])
            for r in range(4, tot_row + 1):
                ws[f"{col}{r}"].number_format = money

        # Summary block
        r0 = tot_row + 3
        ws.cell(r0, 1, "Summary"); ws.cell(r0, 2, "Value")
        for c in (ws.cell(r0, 1), ws.cell(r0, 2)):
            c.fill, c.font = blue, bold_w
        for i, (label, val, kind) in enumerate(summary, 1):
            ws.cell(r0 + i, 1, label)
            cell = ws.cell(r0 + i, 2, val)
            if kind == "money":
                cell.number_format = money
            elif kind == "pct":
                cell.number_format = "0%"
            if label in ("Total raised", "Remaining to goal"):
                ws.cell(r0 + i, 1).font = Font(bold=True)
                cell.font = Font(bold=True)

        # Helpers by player block (to the right of the summary)
        hc = 4
        for j, head in enumerate(["Lottery player", "Helper", "Amount"]):
            c = ws.cell(r0, hc + j, head)
            c.fill, c.font = blue, bold_w
        if grouped:
            for i, (player, helper, amt, _) in enumerate(grouped, 1):
                ws.cell(r0 + i, hc, player)
                ws.cell(r0 + i, hc + 1, helper)
                c = ws.cell(r0 + i, hc + 2, amt)
                c.number_format = money
                if str(helper).startswith("Subtotal for"):
                    for k in range(3):
                        ws.cell(r0 + i, hc + k).font = Font(bold=True)
                        ws.cell(r0 + i, hc + k).fill = light
            last = r0 + len(grouped) + 1
            ws.cell(last, hc, "All helpers"); ws.cell(last, hc + 2, sum(int(p["Amount"] or 0) for p in S["pledges"]))
            ws.cell(last, hc + 2).number_format = money
            for k in range(3):
                ws.cell(last, hc + k).font = Font(bold=True)
        else:
            ws.cell(r0 + 1, hc, "No helpers yet")

        for i, name in enumerate(df.columns, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(14, len(str(name)) + 4)
        ws.column_dimensions["A"].width = 24
        ws.column_dimensions[get_column_letter(hc + 1)].width = max(
            ws.column_dimensions[get_column_letter(hc + 1)].width or 14, 22)
        for row in ws.iter_rows(min_row=3):
            for c in row:
                c.alignment = Alignment(vertical="center")
    return buf.getvalue()


def results_with_helpers():
    """Editable draw results: up to N helpers per lottery player, each with their own amount."""
    st.subheader("Results · helpers · payments")
    n_h = st.number_input("Helpers per person (max)", 1, 6, int(S.get("helper_cols", 2)), key=f"helper_cols_in{S['ver']}",
                          help="How many helpers one person can have. Add more if needed.")
    if n_h != S.get("helper_cols"):
        S["helper_cols"] = int(n_h)
        bump()
        st.rerun()

    by_player = {}
    for p in S["pledges"]:
        by_player.setdefault(p["Helping"], []).append(p)
    rows = []
    for i, r in enumerate(S["results"]):
        chg = S["own"].get(r["Name"])                 # optional changed amount
        own = r["Amount"] if chg is None else chg      # what the player gives
        row = {"Lottery player": r["Name"], "Drawn": r["Amount"], "Changed amount": chg,
               "Player gives": own}
        hs = by_player.get(r["Name"], [])
        for k in range(n_h):
            row[f"Helper {k + 1}"] = hs[k]["Helper"] if k < len(hs) else None
            row[f"Amount {k + 1}"] = hs[k]["Amount"] if k < len(hs) else None
        helped = sum(int(h["Amount"] or 0) for h in hs)
        row["Helpers total"] = helped
        row["Total raised"] = int(own or 0) + helped
        row["Paid"] = bool(S["paid"].get(r["Name"], False))
        rows.append(row)
    df = pd.DataFrame(rows)

    helper_names = sorted({p["Name"] for p in S["people"]} | {p["Helper"] for p in S["pledges"]},
                          key=str.lower)
    cfg = {"Lottery player": st.column_config.TextColumn(width=130),
           "Drawn": st.column_config.NumberColumn(format="$%d", width=75),
           "Changed amount": st.column_config.NumberColumn(
               min_value=0, step=50, format="$%d", width=110,
               help="Optional. Leave empty to use the drawn amount; type a number to change it."),
           "Player gives": st.column_config.NumberColumn(format="$%d", width=95),
           "Helpers total": st.column_config.NumberColumn(format="$%d", width=95),
           "Total raised": st.column_config.NumberColumn(format="$%d", width=95),
           "Paid": st.column_config.CheckboxColumn("Paid", width=60)}
    for k in range(n_h):
        cfg[f"Helper {k + 1}"] = st.column_config.TextColumn(
            width=125, help="Type any name. New names are added to Participants as supporters.")
        cfg[f"Amount {k + 1}"] = st.column_config.NumberColumn(min_value=0, step=50, format="$%d",
                                                                width=70)
    ed = st.data_editor(df, hide_index=True, width="stretch", key=f"res{S['ver']}", column_config=cfg,
                        disabled=["Lottery player", "Drawn", "Player gives", "Helpers total", "Total raised"])

    pledges, paid, changed, own = [], {}, {}, {}
    drawn_of = {r["Name"]: r["Amount"] for r in S["results"]}
    for r in ed.to_dict("records"):
        g = r.get("Changed amount")
        name = r["Lottery player"]
        if g is not None and g == g:
            changed[name] = int(g)
        own[name] = changed.get(name, drawn_of[name])
        for k in range(n_h):
            h, a = r.get(f"Helper {k + 1}"), r.get(f"Amount {k + 1}")
            if isinstance(h, str) and h.strip():
                pledges.append({"Helper": h.strip(), "Helping": r["Lottery player"],
                                "Amount": int(a) if a == a and a is not None else 0})
        paid[r["Lottery player"]] = bool(r.get("Paid"))
    # keep helpers beyond the visible columns
    shown = {r["Name"] for r in S["results"]}
    for name, hs in by_player.items():
        if name in shown and len(hs) > n_h:
            pledges += hs[n_h:]
    if pledges != S["pledges"] or paid != {k: bool(S["paid"].get(k)) for k in paid} or changed != S["own"]:
        S["pledges"], S["paid"], S["own"] = pledges, {**S["paid"], **paid}, changed
        known = {p["Name"].lower() for p in S["people"]}
        for p in pledges:                      # new helper names join the list as supporters
            if p["Helper"].lower() not in known:
                S["people"].append({"Name": p["Helper"], "In lottery": False})
                known.add(p["Helper"].lower())
        bump()
        st.rerun()

    players_give = sum(own.values())
    helped = sum(p["Amount"] for p in pledges)
    per_person = {n: own.get(n, 0) + sum(p["Amount"] for p in pledges if p["Helping"] == n) for n in own}
    paid_total = sum(v for n, v in per_person.items() if S["paid"].get(n))
    goal = S["lock"]["goal"]
    a, b, c, d = st.columns(4)
    a.metric("Players give", f"${players_give:,}")
    b.metric("Helpers give", f"${helped:,}")
    c.metric("Total raised", f"${players_give + helped:,}", help=f"Goal ${goal:,}")
    d.metric("Paid so far", f"${paid_total:,}")
    st.progress(min(1.0, (players_give + helped) / goal) if goal else 0.0,
                text=f"\\${players_give + helped:,} of \\${goal:,} goal")
    st.download_button("⬇️ Download report (Excel)", build_report(),
                       file_name=f"{re.sub(r'[^A-Za-z0-9]+', '_', S['event']).strip('_')}_report.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       type="primary")


with tab3:
    ready = n_lot > 0 and len(tk) > 0
    if not S["lock"] and not ready:
        st.warning("Tick at least one lottery player (Participants) and add tickets (Tickets).")
    else:
        players = S["lock"]["players"] if S["lock"] else sorted(lottery_names())
        done = {r["Name"] for r in S["results"]}
        waiting = [p for p in players if p not in done]
        if S["lock"] and waiting and not remaining_tickets():
            st.warning(f"No tickets left on the wheel — {len(waiting)} player(s) not drawn: "
                       + ", ".join(waiting))
            waiting = []
        if not waiting and not st.session_state.get("spin"):
            st.success("All tickets drawn 🎉")
        else:
            left, right = st.columns([3, 2])
            with right:
                st.markdown(f"**Click a name to spin** · {len(waiting)} left")
                cols = st.columns(2)
                for i, p in enumerate(waiting):
                    cols[i % 2].button(p, key=f"spin_{p}", on_click=spin_for, args=(p,), width="stretch")
                if not waiting:
                    st.success("All tickets drawn 🎉")
            with left:
                sp = st.session_state.get("spin")
                if sp:
                    components.html(wheel_html(sp["t"], sp["target"], sp["name"], sp["amount"],
                                               sp["animate"], S["logo"]), height=600)
                    sp["animate"] = False   # spin only once; later refreshes show the result still
                elif waiting:
                    preview = remaining_tickets() if S["lock"] else ticket_list(S["tiers"])
                    components.html(wheel_html(preview, 0, "", 0, False, S["logo"], show_result=False),
                                    height=600)
        if S["results"]:
            results_with_helpers()
