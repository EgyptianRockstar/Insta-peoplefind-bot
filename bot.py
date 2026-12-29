import os, hmac, hashlib, time
import httpx, psycopg
from fastapi import FastAPI, Request, HTTPException, BackgroundTasks
from fastapi.responses import PlainTextResponse

TOKEN = os.environ["IG_TOKEN"]
SECRET = os.environ["APP_SECRET"]
VERIFY = os.environ["VERIFY_TOKEN"]
DB = os.environ["DATABASE_URL"]
API = "https://graph.instagram.com"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
INTERESTS = ["مسلسلات", "ألعاب", "مزيكا"]
TIMEOUT = 600  # 10 دقايق

with psycopg.connect(DB) as c:
    c.execute("""CREATE TABLE IF NOT EXISTS users(
        id text PRIMARY KEY, state text NOT NULL, interest text,
        partner text, since double precision)""")
    c.execute("CREATE TABLE IF NOT EXISTS blocks(a text, b text)")
    c.execute("CREATE TABLE IF NOT EXISTS reports(a text, b text, at timestamptz DEFAULT now())")

app = FastAPI()

def send(uid, text, buttons=()):
    msg = {"text": text}
    if buttons:
        msg["quick_replies"] = [{"content_type": "text", "title": b, "payload": b} for b in buttons]
    r = httpx.post(f"{API}/me/messages", headers=AUTH,
                   json={"recipient": {"id": uid}, "message": msg})
    if r.is_error:
        print("send error:", r.text)

def username(uid):
    r = httpx.get(f"{API}/{uid}", headers=AUTH, params={"fields": "username"})
    return r.json().get("username")

def set_user(c, uid, state, interest=None, partner=None):
    c.execute("""INSERT INTO users VALUES(%s,%s,%s,%s,%s)
        ON CONFLICT(id) DO UPDATE SET state=excluded.state, interest=excluded.interest,
        partner=excluded.partner, since=excluded.since""",
        (uid, state, interest, partner, time.time()))

def menu(c, uid, out, text="اختار اهتمامك 👇"):
    set_user(c, uid, "menu")
    out.append((uid, text, INTERESTS))

def find_match(c, uid, interest, out):
    row = c.execute("""SELECT id FROM users u WHERE state='waiting' AND interest=%s
        AND id<>%s AND since>%s AND NOT EXISTS(SELECT 1 FROM blocks
        WHERE (a=%s AND b=u.id) OR (a=u.id AND b=%s))
        ORDER BY since LIMIT 1""",
        (interest, uid, time.time() - TIMEOUT, uid, uid)).fetchone()
    if not row:
        set_user(c, uid, "waiting", interest)
        out.append((uid, "جاري البحث... 🔎 لو طولت ابعت: الغاء", ["الغاء"]))
        return
    for me, other in ((uid, row[0]), (row[0], uid)):
        set_user(c, me, "asked", interest, other)
        out.append((me, f"لقينا حد بيحب {interest}! تحب تتعرف عليه؟", ["موافق", "لا"]))

def handle(uid, text):
    out = []
    with psycopg.connect(DB) as c:
        c.execute("SELECT pg_advisory_xact_lock(1)")  # يمنع تطابق اتنين مع نفس الشخص
        row = c.execute("SELECT state,interest,partner,since FROM users WHERE id=%s", (uid,)).fetchone()
        state, interest, partner, since = row or (None, None, None, 0)

        if state == "underage":
            out.append((uid, "البوت ده للـ18 سنة وأكبر بس.", ()))
        elif text == "مسح":
            c.execute("DELETE FROM users WHERE id=%s", (uid,))
            out.append((uid, "مسحنا بياناتك (البلوكات والبلاغات بس بتفضل للأمان).", ()))
        elif state is None:
            set_user(c, uid, "age")
            out.append((uid, "أهلاً! البوت بيعرفك على ناس بنفس اهتمامك. بنحفظ رقم حسابك واهتمامك بس، وابعت مسح في أي وقت. عندك 18 سنة أو أكتر؟", ["أيوه", "لا"]))
        elif state == "age":
            if text == "أيوه":
                menu(c, uid, out)
            elif text == "لا":
                set_user(c, uid, "underage")
                out.append((uid, "آسفين، البوت للـ18 سنة وأكبر بس.", ()))
            else:
                out.append((uid, "عندك 18 سنة أو أكتر؟", ["أيوه", "لا"]))
        elif text in ("بلوك", "ابلاغ") and partner:
            c.execute("INSERT INTO blocks VALUES(%s,%s)", (uid, partner))
            if text == "ابلاغ":
                c.execute("INSERT INTO reports(a,b) VALUES(%s,%s)", (uid, partner))
            other = c.execute("SELECT state,partner FROM users WHERE id=%s", (partner,)).fetchone()
            if other and other[1] == uid and other[0] in ("asked", "yes"):
                menu(c, partner, out, "الطرف التاني مش متاح. اختار تاني 👇")
            menu(c, uid, out, "تمام، مش هنطابقكم تاني. اختار 👇")
        elif text == "الغاء":
            menu(c, uid, out)
        elif state in ("menu", "waiting", "done") and text in INTERESTS:
            find_match(c, uid, text, out)
        elif state in ("asked", "yes"):
            p = c.execute("SELECT state,partner FROM users WHERE id=%s", (partner,)).fetchone()
            alive = p and p[1] == uid and time.time() - since < TIMEOUT
            if not alive or text == "لا":
                if p and p[1] == uid:
                    menu(c, partner, out, "المرة دي ماتمتش. اختار تاني 👇")
                menu(c, uid, out)
            elif text == "موافق" and p[0] == "yes":
                names = {uid: username(partner), partner: username(uid)}
                for me, other in ((uid, partner), (partner, uid)):
                    set_user(c, me, "done", interest, other)
                    out.append((me, f"اتفقتوا 🎉 الأكونت: @{names[me]}\nلو ضايقك ابعت: بلوك أو ابلاغ", ["بلوك", "ابلاغ", "الغاء"]))
            elif text == "موافق":
                set_user(c, uid, "yes", interest, partner)
                out.append((uid, "مستنيين رد الطرف التاني...", ["الغاء"]))
            else:
                out.append((uid, "اختار: موافق أو لا", ["موافق", "لا"]))
        elif state == "waiting":
            out.append((uid, "لسه بندور... ابعت الغاء لو عايز تغير.", ["الغاء"]))
        else:
            menu(c, uid, out)
    for m in out:
        send(*m)

@app.get("/webhook")
def verify(request: Request):
    q = request.query_params
    if q.get("hub.verify_token") == VERIFY:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)

@app.post("/webhook")
async def webhook(request: Request, tasks: BackgroundTasks):
    body = await request.body()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig.encode(), request.headers.get("x-hub-signature-256", "").encode()):
        raise HTTPException(403)
    for entry in (await request.json()).get("entry", []):
        for ev in entry.get("messaging", []):
            m = ev.get("message", {})
            if m.get("text") and not m.get("is_echo"):
                text = m.get("quick_reply", {}).get("payload") or m["text"].strip()
                tasks.add_task(handle, ev["sender"]["id"], text)
    return "ok"
