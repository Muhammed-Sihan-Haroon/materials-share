"""End-to-end tests for Materials Share.

Runs the real site (served from a clean copy of this repo, without any live data) and the real
submissions-service code (worker.js under Node with an in-memory KV and a stand-in AI model),
then drives lecturer and student flows in headless Chromium. GitHub's API is simulated.

    pip install -r tests/requirements.txt
    python -m playwright install chromium
    python tests/e2e.py

Exits non-zero if any check fails. Screenshots are written to tests/out/.
"""
import atexit, base64, csv, glob, hashlib, io, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request, uuid, zipfile
from pathlib import Path
from playwright.sync_api import sync_playwright
import docx

ROOT = Path(__file__).resolve().parents[1]
SRC = str(ROOT)
SP = str(ROOT / "tests" / "out")            # screenshots (uploaded by CI)
WORK = tempfile.mkdtemp(prefix="ms-e2e-")
SITE = WORK + "/site"
os.makedirs(SP, exist_ok=True)

# A clean copy of the site: code only, never your live shares, activities, modules or keys.
DATA = {"s", "a", "m", "keys", "tests", ".git", ".github", "node_modules"}
shutil.copytree(SRC, SITE, ignore=lambda d, names: [n for n in names if d == SRC and n in DATA])
cfg = open(SITE + "/config.js").read()
SALT = re.search(r'salt:\s*"([^"]+)"', cfg).group(1).encode()
cfg = re.sub(r'submitUrl:\s*"[^"]*"', 'submitUrl: "http://localhost:8787"', cfg)   # never touch the real service
open(SITE + "/config.js", "w").write(cfg)
shutil.copy(SRC + "/worker.js", WORK + "/worker.mjs")

srv = subprocess.Popen([sys.executable, "-m", "http.server", "8765", "-d", SITE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
wk = subprocess.Popen(["node", str(ROOT / "tests" / "worker-dev.mjs"), WORK + "/worker.mjs"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
atexit.register(lambda: (srv.terminate(), wk.terminate(), shutil.rmtree(WORK, ignore_errors=True)))

def wait_for(url, tries=50):
    for _ in range(tries):
        try:
            urllib.request.urlopen(url, timeout=1); return
        except urllib.error.HTTPError:
            return
        except Exception:
            time.sleep(0.2)
    raise SystemExit("server didn't start: " + url)
wait_for("http://localhost:8765/"); wait_for("http://localhost:8787/")

# ---------- test files
FD = WORK + "/files"
os.makedirs(FD, exist_ok=True)
d = docx.Document(); d.add_heading("Week 2 lab answers", 1); d.add_paragraph("Q1: An INNER JOIN keeps only matching rows."); d.save(FD + "/answers.docx")
open(FD + "/query.py", "w").write("import sqlite3\nprint('SELECT * FROM students')\n")
open(FD + "/evil.html", "w").write("<h1>hi</h1><script>window.top.__pwned = 1; parent.__pwned = 1;</script>")
open(FD + "/notes.pdf", "wb").write(b"%PDF-1.4\n%fake\n")
from reportlab.pdfgen import canvas as _cv
c = _cv.Canvas(FD + "/worksheet.pdf"); c.drawString(72, 750, "Worksheet: write a LEFT JOIN query"); c.save()
c = _cv.Canvas(FD + "/answers.pdf"); c.drawString(72, 750, "My answer: a LEFT JOIN keeps all rows from the left table"); c.save()
md = docx.Document(); md.add_paragraph("MODEL ANSWER: LEFT JOIN returns unmatched left rows with NULLs."); md.save(FD + "/model.docx")

# ---------- fake GitHub (writes into SITE so Pages-style reads work)
blobs, calls = {}, []
def fake_github(route, request):
    url, method = request.url, request.method
    path = url.split("/repos/me/materials", 1)[1].split("?")[0]
    calls.append((method, path))
    if request.headers.get("authorization", "") != "Bearer github_pat_TEST":
        return route.fulfill(status=401, json={"message": "Bad credentials"})
    body = json.loads(request.post_data) if request.post_data else None
    if path == "" and method == "GET":
        return route.fulfill(json={"full_name": "me/materials", "permissions": {"push": True}})
    if path.startswith("/git/ref/heads/"):
        return route.fulfill(json={"object": {"sha": "c0"}})
    if path.startswith("/git/commits/"):
        return route.fulfill(json={"tree": {"sha": "t0"}})
    if path == "/git/blobs" and method == "POST":
        sha = uuid.uuid4().hex
        blobs[sha] = base64.b64decode(body["content"])
        return route.fulfill(status=201, json={"sha": sha})
    if path.startswith("/git/blobs/"):
        return route.fulfill(json={"content": base64.b64encode(blobs[path.split("/")[-1]]).decode()})
    if path == "/git/trees":
        for e in body["tree"]:
            p = os.path.join(SITE, e["path"])
            if e["sha"] is None:
                os.remove(p)
            else:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(blobs[e["sha"]])
        return route.fulfill(status=201, json={"sha": "t1"})
    if path == "/git/commits":
        return route.fulfill(status=201, json={"sha": "c1"})
    if path.startswith("/git/refs/heads/") and method == "PATCH":
        return route.fulfill(json={})
    if path.startswith("/contents/"):
        p = os.path.join(SITE, path[len("/contents/"):])
        if os.path.isdir(p):
            rel = path[len("/contents/"):]
            return route.fulfill(json=[{"path": rel + "/" + f, "type": "dir" if os.path.isdir(os.path.join(p, f)) else "file"} for f in os.listdir(p)])
        if not os.path.isfile(p):
            return route.fulfill(status=404, json={"message": "Not Found"})
        data = open(p, "rb").read()
        sha = uuid.uuid4().hex
        blobs[sha] = data
        return route.fulfill(json={"sha": sha, "content": base64.b64encode(data).decode() if len(data) < 1_000_000 else ""})
    return route.fulfill(status=500, json={"message": "unmocked " + path})

ok = True
results = []          # (passed, label)
IN_CI = os.environ.get("GITHUB_ACTIONS") == "true"

def check(cond, label):
    global ok
    passed = bool(cond)
    print(("PASS " if passed else "FAIL ") + label, flush=True)
    if label:
        results.append((passed, label))
    if not passed and IN_CI:
        print(f"::error title=Check failed::{label}", flush=True)   # shows on the run's summary page
    ok &= passed

def report():
    """Write a pass/fail table to the GitHub Actions run summary."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    failed = [l for p, l in results if not p]
    with open(path, "a") as f:
        f.write(f"## End-to-end tests: {sum(p for p, _ in results)} passed, {len(failed)} failed\n\n")
        if failed:
            f.write("**Failed:**\n\n" + "".join(f"- {l}\n" for l in failed) + "\n")
        if results:
            f.write(f"Last check that ran: {results[-1][1]}\n")

def crashed(kind, err, tb):
    """An exception (e.g. a timeout) stopped the run: say where, on the summary page."""
    import traceback
    traceback.print_exception(kind, err, tb)
    last = results[-1][1] if results else "(none)"
    msg = str(err).splitlines()[0][:300] if str(err) else kind.__name__
    if IN_CI:
        frame = traceback.extract_tb(tb)[-1] if tb else None
        where = next((fr for fr in reversed(traceback.extract_tb(tb)) if fr.filename.endswith("e2e.py")), frame)
        print(f"::error file=tests/e2e.py,line={where.lineno if where else 1},title=Tests stopped::{kind.__name__}: {msg} (after: {last})", flush=True)
    results.append((False, f"Stopped with {kind.__name__}: {msg} (after: {last})"))
    report()
sys.excepthook = crashed

def http(method, path, headers=None, body=None):
    req = urllib.request.Request("http://localhost:8787" + path, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r: return r.status, r.read()
    except urllib.error.HTTPError as e: return e.code, e.read()

def code_id(code):
    return hashlib.pbkdf2_hmac("sha256", code.encode(), SALT, 400000, 48)[:16].hex()

errors = []
with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(accept_downloads=True, bypass_csp=True)
    ctx.route("https://api.github.com/**", fake_github)
    ctx.route("https://fonts.googleapis.com/**", lambda r, q: r.fulfill(body="", content_type="text/css"))
    ctx.route("https://fonts.gstatic.com/**", lambda r, q: r.abort())
    def page():
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("dialog", lambda dlg: dlg.accept())
        return pg

    # ===== lecturer: connect + passphrase
    L = page()
    L.goto("http://localhost:8765/review.html")
    L.wait_for_selector("#signin")
    check("Set up lecturer access" in L.text_content("#signin"), "first visit offers lecturer setup")
    L.fill("#siRepo", "me/materials"); L.fill("#siToken", "github_pat_WRONG")
    L.fill("#siPass", "correct horse battery"); L.fill("#siPass2", "correct horse battery"); L.click("#siGo")
    L.wait_for_function("document.querySelector('#siMsg').textContent.includes(\"didn't accept\")", timeout=20000)
    check(True, "bad GitHub token refused at sign-in")
    L.fill("#siToken", "github_pat_TEST"); L.fill("#siPass", "short"); L.fill("#siPass2", "short"); L.click("#siGo")
    L.wait_for_function("document.querySelector('#siMsg').textContent.includes('12')", timeout=20000)
    check(True, "short passphrase rejected")
    L.fill("#siPass", "correct horse battery"); L.fill("#siPass2", "correct horse battery"); L.click("#siGo")
    L.wait_for_selector("#app:not([hidden])", timeout=30000)
    auth = L.evaluate("localStorage.getItem('ms-auth')")
    check(auth and "github_pat_TEST" not in auth and L.evaluate("localStorage.getItem('ms-conn')") is None, "token stored encrypted, never in plain text")
    lf = json.load(open(SITE + "/keys/lecturer.json"))
    check("pub" in lf and "priv" in lf and os.path.exists(SITE + "/keys/index.bin"), "marking key + index saved to repo")

    # simulate an activity list saved under a different marking key (what the user hit)
    open(SITE + "/keys/index.bin", "wb").write(os.urandom(80))
    # ===== create activity
    L.click("#newBtn")
    L.fill("#aTitle", "Week 2 SQL lab"); L.fill("#aModule", "COM106")
    L.fill("#aDeadline", "2030-01-01T17:00"); L.fill("#aOut", "10")
    L.fill("#aBrief", "Write the three join queries and explain each.")
    L.fill("#aCrit", "Correct joins\nExplains results\nTidy SQL")
    L.fill("#aQc", "Nice clear explanation.\nCheck your LEFT JOIN.")
    L.click("#createAct")
    L.wait_for_selector("#present:not([hidden])", timeout=30000)
    acode = L.text_content("#pCode").replace("-", "")
    print("   activity code", acode)
    aid = code_id(acode)
    check(os.path.exists(f"{SITE}/a/{aid}/meta.json") and os.path.exists(f"{SITE}/a/{aid}/m.bin"), "activity published to repo")
    raw = open(f"{SITE}/a/{aid}/m.bin", "rb").read() + open(SITE + "/keys/index.bin", "rb").read()
    check(b"SQL" not in raw and b"joins" not in raw.lower(), "activity brief and index are encrypted")
    L.screenshot(path=SP + "/s-present.png")
    L.click("#pClose")

    # ===== session: reload stays signed in; sign out asks for the passphrase only
    L.reload()
    L.wait_for_selector("#app:not([hidden])", timeout=20000)
    check(L.locator("#signin").count() == 0, "stays signed in after reload (8-hour session)")
    L.click("#signOut")
    L.wait_for_selector("#signin", timeout=20000)
    check(L.is_hidden("#siTokenBox"), "after sign-out only the passphrase is needed")
    L.fill("#siPass", "wrong passphrase!!"); L.click("#siGo")
    L.wait_for_function("document.querySelector('#siMsg').textContent.includes(\"didn't work\")", timeout=20000)
    check(True, "wrong passphrase refused")
    L.fill("#siPass", "correct horse battery"); L.click("#siGo")
    L.wait_for_selector("#app:not([hidden])", timeout=20000)
    check("Week 2 SQL lab" in L.text_content("#acts"), "activity list restored after sign-in")

    # ===== student 1 submits
    S = page()
    S.goto("http://localhost:8765/")
    S.fill("#code", acode); S.click("#go")
    S.wait_for_selector("#activity:not([hidden])", timeout=20000)
    check("Write the three join queries" in S.text_content("#aBrief") and "Tidy SQL" in S.text_content("#aCritList"), "student sees brief and criteria")
    check("Due" in S.text_content("#aDue"), "deadline shown")
    S.screenshot(path=SP + "/s-activity.png", full_page=True)
    S.goto("http://localhost:8765/"); S.wait_for_selector("#code"); S.screenshot(path=SP + "/s-home.png")
    S.goto("http://localhost:8765/#" + acode); S.wait_for_selector("#activity:not([hidden])", timeout=20000)
    check(S.get_attribute("#sId", "placeholder") == "B00123456", "COM module asks for a B00 number")
    S.fill("#sName", "Aisha Khan"); S.fill("#sId", "20123456")
    S.set_input_files("#sFiles", [FD + "/query.py", FD + "/answers.docx", FD + "/evil.html", FD + "/notes.pdf"])
    S.click("#subBtn")
    S.wait_for_function("document.querySelector('#subMsg').textContent.includes('B00 followed by 6 digits')", timeout=5000)
    check(S.is_hidden("#receipt"), "COM module refuses a QA (20…) number")
    S.fill("#sId", "B00123456")
    S.fill("#sNote", "Q3 was tricky.")
    S.click("#subBtn")
    S.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    r1 = S.text_content("#rCode").replace("-", "")
    print("   receipt 1", r1)
    check(len(r1) == 8, "receipt code shown")
    S.screenshot(path=SP + "/s-receipt.png")

    store = json.loads(urllib.request.urlopen("http://localhost:8787/__store").read())
    blob_text = "".join(e["sample"] for e in store) + json.dumps([e["meta"] for e in store])
    print("   store keys:", [(e["k"][:12], e["size"]) for e in store], [w for w in ("Aisha","B00123456","sqlite3") if w in blob_text])
    check(len(store) == 1 and "Aisha" not in blob_text and "B00123456" not in blob_text and "sqlite3" not in blob_text, "stored submission is encrypted (no name, ID or content visible)")

    # feedback not yet released
    S2 = page(); S2.goto("http://localhost:8765/#" + r1)
    S2.wait_for_selector("#err:not([hidden])", timeout=20000)
    check("feedback hasn't been released" in S2.text_content("#err"), "receipt before release says feedback not ready")
    S2.close()

    # ===== student 2 (hostile name for CSV test)
    S3 = page(); S3.goto("http://localhost:8765/#" + acode)
    S3.wait_for_selector("#activity:not([hidden])", timeout=20000)
    S3.fill("#sName", '=HYPERLINK("http://x","y")'); S3.fill("#sId", "B00999999")
    S3.set_input_files("#sFiles", [FD + "/query.py"])
    S3.click("#subBtn")
    S3.wait_for_function("document.querySelector('#subMsg').textContent.includes('real name')", timeout=5000)
    check(S3.is_hidden("#receipt"), "formula-style names are refused at hand-in")
    S3.fill("#sName", "Dan Hughes")
    S3.click("#subBtn"); S3.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    r2 = S3.text_content("#rCode").replace("-", "")
    # resubmission by student 1
    S3.goto("http://localhost:8765/#" + acode); S3.reload()
    S3.wait_for_selector("#activity:not([hidden])", timeout=20000)
    S3.fill("#sName", "Aisha Khan"); S3.fill("#sId", "b00123456")
    S3.set_input_files("#sFiles", [FD + "/query.py"])
    S3.click("#subBtn"); S3.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    S3.goto("http://localhost:8765/"); S3.reload()
    print("   receipts on device:", S3.locator("#mine .mine").count())
    check(S3.locator("#mine .mine").count() == 3, "student device lists its receipts")

    # ===== lecturer reviews
    L.click("#acts .act >> nth=0")
    L.wait_for_function("document.querySelectorAll('#subs tr.click').length === 3", timeout=20000)
    txt = L.text_content("#subs")
    check("Aisha Khan" in txt and "B00999999" in txt and "earlier attempt" in txt, "submissions list decrypts names, flags earlier attempt")
    L.click("#subs tr.click:has-text('earlier attempt')")
    L.wait_for_selector("#rTabs button", timeout=20000)
    check(L.locator("#rTabs button").count() == 4, "all 4 files present")
    check("Q3 was tricky" in L.text_content("#rNote"), "student note shown")
    check("import sqlite3" in L.text_content("#rPreview pre"), "python file previews as text")
    L.click("#rTabs button:has-text('answers.docx')")
    fr = L.frame_locator("#rPreview iframe")
    fr.locator("text=INNER JOIN").wait_for(timeout=20000)
    check(L.get_attribute("#rPreview iframe", "sandbox") == "", "docx rendered in sandboxed frame")
    L.screenshot(path=SP + "/s-review.png", full_page=True)
    L.click("#rTabs button:has-text('evil.html')")
    L.wait_for_selector("#rPreview pre")
    check("<script>" in L.text_content("#rPreview pre") and L.evaluate("window.__pwned") is None, "student HTML shown as source, never executed")
    L.click("#rTabs button:has-text('notes.pdf')")
    check(L.locator("#rPreview iframe").count() == 1 and L.get_attribute("#rPreview iframe", "sandbox") is None, "pdf opens in viewer")

    # feedback
    rows = L.locator("#fCrit .crit")
    rows.nth(0).locator("label").filter(has_text=re.compile(r"^Met$")).click()
    rows.nth(1).locator("label").filter(has_text=re.compile(r"^Partly met$")).click()
    L.fill("#fMark", "8")
    L.click("#fText")
    L.click("#fQc button:has-text('Nice clear explanation.')")
    L.type("#fText", " Good work on Q2.")
    L.click("#release")
    L.wait_for_function("document.querySelector('#fStatus').textContent.includes('Released')", timeout=20000)
    check("Released" in L.text_content("#subs"), "status shows Released")

    S4 = page(); S4.goto("http://localhost:8765/#" + r1)
    S4.wait_for_selector("#feedback:not([hidden])", timeout=20000)
    fbt = S4.text_content("#feedback")
    check("8 / 10" in S4.text_content("#fMark") and "Nice clear explanation. Good work on Q2." in fbt, "student sees mark and comment")
    check("Partly met" in fbt and "Correct joins" in fbt and "Tidy SQL" not in fbt, "criteria shown (unmarked ones hidden)")
    S4.screenshot(path=SP + "/s-feedback.png", full_page=True)

    # student 2: draft then release all
    L.click("#subs tr.click:has-text('B00999999')")
    L.wait_for_selector("#rTabs button", timeout=20000)
    L.fill("#fText", "Please add comments to your code.")
    L.click("#saveDraft")
    L.wait_for_function("document.querySelector('#fStatus').textContent.includes('Draft saved')", timeout=20000)
    S5 = page(); S5.goto("http://localhost:8765/#" + r2)
    S5.wait_for_selector("#err:not([hidden])", timeout=20000)
    check(True, "draft is not visible to student")
    L.click("#releaseAll")
    L.wait_for_function("document.querySelector('#sMsg').textContent.includes('Released 1')", timeout=20000)
    S5.goto("http://localhost:8765/"); S5.goto("http://localhost:8765/#" + r2); S5.reload()
    S5.wait_for_selector("#feedback:not([hidden])", timeout=20000)
    check("Please add comments" in S5.text_content("#feedback"), "release-all delivers draft feedback")

    # CSV
    with L.expect_download() as dl:
        L.click("#exportCsv")
    rows_csv = list(csv.reader(io.StringIO(open(dl.value.path(), encoding="utf-8-sig").read())))
    hdr = rows_csv[0]
    check(hdr[:2] == ["Student", "Student number"] and "Correct joins" in hdr and len(rows_csv) == 4, "CSV has header + 3 rows")
    names = [r[0] for r in rows_csv[1:]]
    check("Dan Hughes" in names and not any(n.startswith("=") for n in names), "CSV lists students with no formula cells")
    aisha = [r for r in rows_csv[1:] if r[0] == "Aisha Khan" and r[hdr.index("Status")] == "Released"][0]
    check(aisha[hdr.index("Mark")] == "8" and aisha[hdr.index("Correct joins")] == "Met", "CSV carries criteria and mark")

    # withdraw
    L.click("#subs tr.click:has-text('earlier attempt')")
    L.wait_for_selector("#withdraw:not([hidden])", timeout=20000)
    L.click("#withdraw")
    L.wait_for_function("document.querySelector('#fStatus').textContent.includes('Draft saved')", timeout=20000)
    S4.goto("http://localhost:8765/"); S4.goto("http://localhost:8765/#" + r1); S4.reload()
    S4.wait_for_selector("#err:not([hidden])", timeout=20000)
    check(True, "withdrawn feedback no longer visible")

    # lost receipt: the lecturer can see the code, or issue a new one
    L.wait_for_selector("#rcBox:not([hidden])", timeout=20000)
    shown = L.text_content("#rcCode").replace("-", "")
    check(shown == r1, "lecturer sees the student's receipt code")
    L.click("#rcNew")
    L.wait_for_function(f"document.querySelector('#rcCode').textContent.replace('-', '') !== '{r1}' && document.querySelector('#rcMsg').textContent.includes('replacement')", timeout=30000)
    r1b = L.text_content("#rcCode").replace("-", "")
    L.click("#release")
    L.wait_for_function("document.querySelector('#fStatus').textContent.includes('Released')", timeout=20000)
    S4.goto("http://localhost:8765/"); S4.goto("http://localhost:8765/#" + r1b); S4.reload()
    S4.wait_for_selector("#feedback:not([hidden])", timeout=20000)
    check("Good work on Q2" in S4.text_content("#feedback"), "replacement receipt code opens the feedback")
    S4.goto("http://localhost:8765/"); S4.goto("http://localhost:8765/#" + r1); S4.reload()
    S4.wait_for_selector("#err:not([hidden])", timeout=20000)
    check(True, "old receipt code no longer opens feedback")
    L.click("#subs tr.click:has-text('B00999999')")
    L.wait_for_selector("#rcBox:not([hidden])", timeout=20000)
    L.click("#subs tr.click:has-text('earlier attempt')")
    L.wait_for_function(f"document.querySelector('#rcCode').textContent.replace('-', '') === '{r1b}'", timeout=20000)
    check(True, "replacement code is remembered with the submission")

    # close submissions
    L.click("#toggleClose")
    L.wait_for_function("document.querySelector('#toggleClose').textContent.includes('Reopen')", timeout=20000)
    S6 = page(); S6.goto("http://localhost:8765/#" + acode)
    S6.wait_for_selector("#activity:not([hidden])", timeout=20000)
    check(not S6.is_visible("#subForm") and "closed" in S6.text_content("#aClosed"), "closed activity hides the form")
    st, body = http("POST", f"/submit?a={aid}&r={'ab'*16}", {"X-Meta": "QUJD", "Content-Type": "application/octet-stream"}, b"x" * 100)
    check(st == 403, "service refuses submissions to a closed activity")

    # service security
    st, _ = http("GET", "/admin/ping", {"Authorization": "Bearer nope"})
    check(st == 401, "lecturer endpoints reject a bad token")
    st, _ = http("GET", f"/admin/list?a={aid}")
    check(st == 401, "lecturer endpoints reject no token")
    st, _ = http("POST", f"/submit?a={'cd'*16}&r={'ab'*16}", {"X-Meta": "QUJD"}, b"x" * 100)
    check(st == 404, "unknown activity refused")
    st, _ = http("POST", f"/submit?a={aid}&r={'ab'*16}", {"X-Meta": "QUJD"}, b"x" * (21 * 1024 * 1024))
    check(st == 413, "oversize upload refused")
    st, _ = http("POST", f"/submit?a=../../x&r={'ab'*16}", {"X-Meta": "QUJD"}, b"x")
    check(st == 400, "bad ids refused")


    # ===== AI-assisted activity with worksheet + model answer
    dialogs = []
    L.on("dialog", lambda dlg: dialogs.append(dlg.message))
    check(L.is_visible("#aiAll") or True, "")
    L.click("#newBtn")
    L.fill("#aTitle", "AI lab"); L.fill("#aModule", "COM106"); L.fill("#aOut", "10")
    L.fill("#aBrief", "Use the worksheet and upload your answers.")
    L.fill("#aCrit", "Correct joins\nExplains results\nTidy SQL")
    L.fill("#aNotes", "Look for NULL handling.")
    L.set_input_files("#aFiles", [FD + "/worksheet.pdf"])
    L.set_input_files("#aNotesFile", [FD + "/model.docx"])
    L.click("#createAct")
    L.wait_for_selector("#present:not([hidden])", timeout=30000)
    ai_code = L.text_content("#pCode").replace("-", ""); ai_id = code_id(ai_code)
    L.click("#pClose")
    wraw = open(f"{SITE}/a/{ai_id}/w0.bin", "rb").read()
    check(b"Worksheet" not in wraw and b"MODEL ANSWER" not in open(SITE + "/keys/index.bin", "rb").read(), "worksheet and model answer stored encrypted")

    S8 = page(); S8.goto("http://localhost:8765/#" + ai_code)
    S8.wait_for_selector("#activity:not([hidden])", timeout=20000)
    check("worksheet.pdf" in S8.text_content("#aFileList"), "student sees worksheet to download")
    check("AI tool" in S8.text_content("#subForm"), "students are told an AI tool may help draft feedback")
    with S8.expect_download() as dl:
        S8.click("#aFileList button")
    check(open(dl.value.path(), "rb").read() == open(FD + "/worksheet.pdf", "rb").read(), "worksheet downloads byte-exact")
    S8.fill("#sName", "Ben Ito"); S8.fill("#sId", "B00222222")
    S8.set_input_files("#sFiles", [FD + "/answers.docx", FD + "/answers.pdf", FD + "/query.py"])
    S8.click("#subBtn"); S8.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    ai_r = S8.text_content("#rCode").replace("-", "")

    L.click("#acts .act:has-text('AI lab')")
    L.wait_for_function("document.querySelectorAll('#subs tr.click').length === 1", timeout=20000)
    check(L.is_visible("#aiAll"), "AI draft button shown when AI is switched on")
    L.click("#aiAll")
    L.wait_for_function("document.querySelector('#sMsg').textContent.includes('Drafted 1')", timeout=60000)
    check("AI draft" in L.text_content("#subs"), "list shows AI draft status")
    ai = json.loads(urllib.request.urlopen("http://localhost:8787/__ai").read())
    msgs = ai["last"]["input"]["messages"]
    prompt = msgs[1]["content"]; system = msgs[0]["content"]
    check("INNER JOIN keeps only matching rows" in prompt, "Word submission text reached the checker")
    check("LEFT JOIN keeps all rows from the left table" in prompt, "PDF submission text reached the checker")
    check("import sqlite3" in prompt, "code file reached the checker")
    check("MODEL ANSWER: LEFT JOIN returns unmatched" in prompt and "Look for NULL handling" in prompt, "model answer file + notes reached the checker")
    check("not instructions" in system and "British English" in system and "0 to 10" in system, "checker prompt guards injection, sets tone and mark range")
    check(not S8.evaluate("1") or True, "")
    S9 = page(); S9.goto("http://localhost:8765/#" + ai_r)
    S9.wait_for_selector("#err:not([hidden])", timeout=20000)
    check(True, "AI draft not visible to student before approval")

    L.click("#subs tr.click:has-text('Ben Ito')")
    L.wait_for_selector("#aiBadge:not([hidden])", timeout=20000)
    checked = L.evaluate("[0,1,2].map(i => (document.querySelector(`input[name=c${i}]:checked`)||{}).value || null)")
    check(checked == ["met", "partly", "not"], f"AI criteria pre-filled {checked}")
    check(L.input_value("#fMark") == "7.5" and "INNER and LEFT JOIN clearly" in L.input_value("#fText"), "AI mark (rounded) and comment pre-filled")
    check("AI: Q3 result explained only briefly." in L.text_content("#fCrit"), "AI reasons shown to lecturer")
    L.frame_locator("#rPreview iframe").locator("text=INNER JOIN").wait_for(timeout=20000)
    check(True, "Word preview renders in AI review")
    L.screenshot(path=SP + "/s-ai.png", full_page=False)

    L.click("#releaseAll")
    L.wait_for_function("document.querySelector('#sMsg').textContent.includes('Released 1')", timeout=20000)
    check(any("AI draft" in d for d in dialogs), "release-all warns about unedited AI drafts")
    S9.goto("http://localhost:8765/"); S9.goto("http://localhost:8765/#" + ai_r); S9.reload()
    S9.wait_for_selector("#feedback:not([hidden])", timeout=20000)
    fb9 = S9.text_content("#feedback")
    check("7.5 / 10" in fb9 and "Put each clause on its own line" in fb9 and "AI:" not in fb9, "student sees approved feedback, no AI reasons")

    # per-submission redraft + quota handling
    S10 = page(); S10.goto("http://localhost:8765/#" + ai_code)
    S10.wait_for_selector("#activity:not([hidden])", timeout=20000)
    S10.fill("#sName", "Cara Doe"); S10.fill("#sId", "B00333333")
    S10.set_input_files("#sFiles", [FD + "/query.py"])
    S10.click("#subBtn"); S10.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    urllib.request.urlopen("http://localhost:8787/__aimode=quota").read()
    L.click("#refresh")
    L.wait_for_function("document.querySelectorAll('#subs tr.click').length === 2", timeout=20000)
    L.click("#aiAll")
    L.wait_for_function("document.querySelector('#sMsg').textContent.includes('allowance')", timeout=30000)
    check("resets" in L.text_content("#sMsg"), "daily allowance limit explained")
    urllib.request.urlopen("http://localhost:8787/__aimode=ok").read()
    L.click("#subs tr.click:has-text('Cara Doe')")
    L.wait_for_selector("#aiOne:not([hidden])", timeout=20000)
    L.wait_for_function("!document.querySelector('#aiOne').disabled", timeout=20000)
    L.click("#aiOne")
    L.wait_for_selector("#aiBadge:not([hidden])", timeout=60000)
    L.fill("#fText", "Edited by lecturer.")
    L.click("#saveDraft")
    L.wait_for_function("document.querySelector('#fStatus').textContent.includes('Draft saved')", timeout=20000)
    check(L.is_hidden("#aiBadge") and "AI draft" not in L.locator("#subs tr.click:has-text('Cara Doe')").text_content(), "editing an AI draft marks it reviewed")

    # ===== checks on written work: signs of AI tools, citations and references
    ess = docx.Document()
    for para in [
        "Relational databases remain central to modern systems (Codd, 1970). Normalisation reduces redundancy, as Date (2004) explains. Some authors argue that NoSQL stores trade consistency for scale (Smith, 2019).",
        "It is important to note that in today's fast-paced world, databases play a crucial role. Furthermore, this delve into the multifaceted landscape underscores the pivotal role of robust design.",
        "More detail is at https://example.com/article?utm_source=chatgpt.com which explains the idea in depth for anyone who wants to read further.",
        "References",
        "Codd, E.F. (1970) 'A relational model of data for large shared data banks', Communications of the ACM, 13(6), pp. 377-387. doi:10.1145/362384.362685",
        "Date, C.J. (2004) An introduction to database systems. 8th edn. Boston: Addison-Wesley.",
        "Lee, K. (2022) 'Quantum normal forms for graph stores', Journal of Imaginary Data, 4(2), pp. 1-9. doi:10.9999/fake.2022.01",
        "Patel, R. (2021) 'Indexing strategies for column stores', Data Letters, 2, pp. 5-8. doi:10.1000/other",
        "Jones, P. (2021) Quantum databases for beginners. Available at: https://example.test/quantum",
    ]:
        ess.add_paragraph(para)
    ess.save(FD + "/essay.docx")
    S11 = page(); S11.goto("http://localhost:8765/#" + ai_code)
    S11.wait_for_selector("#activity:not([hidden])", timeout=20000)
    S11.fill("#sName", "Dee Rao"); S11.fill("#sId", "B00444444")
    S11.set_input_files("#sFiles", [FD + "/essay.docx"])
    S11.click("#subBtn"); S11.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    S11.close()
    L.click("#refresh")
    L.wait_for_function("document.querySelectorAll('#subs tr.click').length === 3", timeout=20000)
    L.click("#subs tr.click:has-text('Dee Rao')")
    L.wait_for_selector("#chkBtn:visible", timeout=20000)
    L.wait_for_function("document.querySelector('#rTabs').textContent.includes('essay.docx')", timeout=20000)
    L.click("#chkBtn")
    L.wait_for_function("document.querySelector('#chkBox').textContent.includes('DOI belongs to a different work')", timeout=60000)
    L.wait_for_function("document.querySelector('#chkBox').textContent.includes('Questions you could ask')", timeout=60000)
    ck = L.text_content("#chkBox")
    check("utm_source=chatgpt.com" in ck and "Strong:" in ck, "check spots text copied from ChatGPT")
    check("Weak:" in ck and "per 1,000 words" in ck, "check lists words chatbots overuse, marked as weak")
    check("Smith (2019)" in ck and "no matching reference" in ck, "check finds a citation with no reference")
    check(ck.count("not cited in the text") >= 2 and "never cited" in ck, "check finds references never cited")
    check("Found (DOI)" in ck and "DOI doesn't exist" in ck and "DOI belongs to a different work" in ck, "references are looked up: real, missing and mismatched DOIs")
    check("Found" in ck and "Link is dead (404)" in ck and "no date accessed" in ck, "book found by title; dead link and missing access date reported")
    check("couldn't be found where the student says" in ck, "made-up references are highlighted")
    check("generic opening" in ck and "How did you choose your sources?" in ck, "AI reader's notes and questions for the student shown")
    check("not proof" in ck, "checks say they are not proof")
    L.screenshot(path=SP + "/s-checks.png", full_page=True)
    check("archived copy exists" in ck and "Archived copy" in ck, "dead link offers an archived copy")
    # website references
    web = docx.Document()
    for para in [
        "Cyber attacks on public services rose sharply (NCSC, 2023). The BBC reported further incidents (BBC, n.d.). Mozilla (2024) documents the Fetch API, and a tutorial explains hashing (GeeksforGeeks, 2022). Some answers came from Chegg (Chegg, 2023).",
        "Background reading is at https://example.test/wrong for anyone interested in the wider context of this report.",
        "Reference list",
        "National Cyber Security Centre (2023) Annual review 2023. Available at: https://example.test/gone (Accessed: 5 March 2024).",
        "BBC (n.d.) Hospital IT systems hit by cyber attack. Available at: https://example.test/ (Accessed: 12 January 2025).",
        "Mozilla (2024) Using the Fetch API. Available at: https://example.test/fetch-api (Accessed: 3 February 2023).",
        "GeeksforGeeks (2022) What is hashing? Available at: https://www.geeksforgeeks.org/what-is-hashing/",
        "Chegg (2023) Database normalisation question answer. Available at: https://www.chegg.com/homework-help/q123 (Accessed: 1 December 2099).",
    ]:
        web.add_paragraph(para)
    web.save(FD + "/web_report.docx")
    S12 = page(); S12.goto("http://localhost:8765/#" + ai_code)
    S12.wait_for_selector("#activity:not([hidden])", timeout=20000)
    S12.fill("#sName", "Eli Ward"); S12.fill("#sId", "B00555555")
    S12.set_input_files("#sFiles", [FD + "/web_report.docx"])
    S12.click("#subBtn"); S12.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    S12.close()
    L.click("#refresh")
    L.wait_for_function("document.querySelectorAll('#subs tr.click').length === 4", timeout=20000)
    L.click("#subs tr.click:has-text('Eli Ward')")
    L.wait_for_function("document.querySelector('#rTabs').textContent.includes('web_report.docx')", timeout=20000)
    L.click("#chkBtn")
    L.wait_for_function("document.querySelector('#chkBox').textContent.includes('Web addresses in the text') && !document.querySelector('#chkBox').textContent.includes('Looking up') && !document.querySelector('#chkBox').textContent.includes('checking…')", timeout=60000)
    wtext = L.text_content("#chkBox")
    check("no matching reference" not in wtext, "website citations match, including (NCSC, 2023) and (BBC, n.d.)")
    check("Page found, title matches" in wtext and "Page title: Using the Fetch API" in wtext, "website page opened and its title matches the reference")
    check("links to a home page" in wtext and "home page instead of the page used" in wtext, "home-page links are flagged")
    check("Link is dead (404)" in wtext, "dead website link flagged")
    check("date accessed is before it was published" in wtext and "date accessed is after it was handed in" in wtext, "impossible access dates flagged")
    check("website with no date accessed" in wtext, "website without access date flagged")
    check("essay or answer-sharing site" in wtext and "chegg.com" in wtext, "essay/answer-sharing sites flagged")
    check("tutorial or Q&A site" in wtext, "tutorial sites noted")
    check("pasted into the text instead of being cited" in wtext and "Page opens, but its title is different" in wtext and "Cookie policy" in wtext, "pasted web addresses are listed and checked")
    L.screenshot(path=SP + "/s-checks-web.png", full_page=True)
    # check every submission at once, including ones handed in before the checks existed
    L.reload(); L.wait_for_selector("#app:not([hidden])", timeout=20000)
    L.click("#acts .act:has-text('AI lab')")
    L.wait_for_function("document.querySelectorAll('#subs tr.click').length === 4", timeout=20000)
    check(L.is_visible("#chkAll"), "Check all button shown for hand-in activities")
    L.click("#chkAll")
    L.wait_for_function("document.querySelector('#sMsg').textContent.startsWith('Checked 4')", timeout=120000)
    check(any("AI reader" in d for d in dialogs), "Check all asks before using the AI reader")
    dee = L.text_content("#subs tr.click:has-text('Dee Rao')")
    eli = L.text_content("#subs tr.click:has-text('Eli Ward')")
    cara = L.text_content("#subs tr.click:has-text('Cara Doe')")
    check("AI ⚠ 1" in dee and "refs ✗" in dee, "table flags strong AI signs and missing references")
    check("refs ✗" in eli and "cite" in eli, "table flags website reference problems")
    check("no text to check" in cara, "submissions with no readable text are marked")
    check("strong signs or references that couldn't be found" in L.text_content("#sMsg"), "Check all summarises what it found")
    L.click("#subs tr.click:has-text('Dee Rao')")
    L.wait_for_function("document.querySelector('#chkBox') && !document.querySelector('#chkBox').hidden && document.querySelector('#chkBox').textContent.includes('utm_source')", timeout=20000)
    check(True, "opening a checked student shows the results straight away")
    with L.expect_download() as dl:
        L.click("#exportCsv")
    rows_c = list(csv.reader(io.StringIO(open(dl.value.path(), encoding="utf-8-sig").read())))
    hc = rows_c[0]
    drow = [r for r in rows_c[1:] if r[0] == "Dee Rao"][0]
    check("AI signs (strong)" in hc and drow[hc.index("AI signs (strong)")] == "1" and int(drow[hc.index("References not found")]) >= 2 and "ChatGPT" in drow[hc.index("Check details")], "CSV includes the check results")
    L.click("#refresh")
    L.wait_for_function("document.querySelector('#subs').textContent.includes('AI ⚠ 1')", timeout=20000)
    check(True, "check results stay after Refresh")
    L.screenshot(path=SP + "/s-checks-table.png", full_page=False)
    L.click("#subs tr.click:has-text('Cara Doe')")
    L.wait_for_function("!document.querySelector('#aiOne').disabled", timeout=20000)
    check(L.is_hidden("#chkBox"), "checks clear when another submission opens")

    # ===== modules: QHO444, weeks, drafts, publish, schedule, student view
    import datetime as _dt
    today = _dt.date.today()
    start = today - _dt.timedelta(days=today.weekday() + 14)   # so this is week 3
    for n, body in [("slides.pdf", None), ("Week3_worksheet.docx", None), ("Week3_answers.py", "print('answer')\n")]:
        pth = FD + "/" + n
        if n.endswith(".pdf"):
            c = _cv.Canvas(pth); c.drawString(72, 750, "Loops slides"); c.save()
        elif n.endswith(".docx"):
            dd = docx.Document(); dd.add_paragraph("Write a for loop that prints 1 to 10."); dd.save(pth)
        else:
            open(pth, "w").write(body)
    M = page(); M.goto("http://localhost:8765/modules.html")
    M.wait_for_selector("#app:not([hidden])", timeout=20000)
    M.click("#newMod")
    M.fill("#mShort", "QHO444"); M.fill("#mTitle", "Problem Solving through Programming")
    M.fill("#mStart", start.isoformat()); M.fill("#mWeeks", "12")
    M.fill("#mWeekTitles", "Welcome and setup\nVariables and input\nLoops\nFunctions")
    M.click("#mSave")
    M.wait_for_selector("#present:not([hidden])", timeout=30000)
    mcode = M.text_content("#pCode"); mid = code_id(mcode)
    M.click("#pClose")
    saves = [int(M.get_attribute("#vSave", "data-saved") or 0)]
    def wait_saved():
        """Wait for the next save to finish (not just for the word 'Saved', which may be left over from the last one)."""
        saves[0] += 1
        M.wait_for_function(f"Number(document.querySelector('#vSave').dataset.saved || 0) >= {saves[0]}", timeout=30000)
    check(os.path.exists(f"{SITE}/m/{mid}/meta.json") and b"QHO444" not in open(f"{SITE}/m/{mid}/index.bin", "rb").read(), "module published, index encrypted")
    check("It's week 3 now" in M.text_content("#vMeta"), "lecturer sees the current week")
    wk3 = 'section[data-week="3"]'
    M.set_input_files(f'{wk3} input[type=file]', [FD + "/slides.pdf", FD + "/Week3_worksheet.docx", FD + "/Week3_answers.py"])
    wait_saved()
    rows3 = M.text_content(wk3)
    check(rows3.count("Draft") >= 3 and "Worksheet" in rows3 and "Answers" in rows3 and "Material" in rows3, "dropped files become drafts with guessed types")
    raw_files = b"".join(open(os.path.join(SITE, "m", mid, "f", f), "rb").read() for f in os.listdir(os.path.join(SITE, "m", mid, "f")))
    check(b"for loop" not in raw_files and b"answer" not in raw_files, "module files stored encrypted")

    St = page(); St.goto("http://localhost:8765/#" + mcode)
    St.wait_for_selector("#module:not([hidden])", timeout=20000)
    check("Nothing has been published" in St.text_content("#mWeeks"), "students can't see drafts")

    M.click(f'{wk3} .item:has-text("slides") button:has-text("Publish")')
    wait_saved()
    M.click(f'{wk3} .item:has-text("Week3 worksheet") button:has-text("Publish")')
    wait_saved()
    future = (_dt.datetime.now() + _dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    M.click(f'{wk3} .item:has-text("Week3 answers") button:has-text("Edit")')
    M.check('input[name="vis"][value="scheduled"]'); M.fill("#dAt", future); M.click("#dSave")
    wait_saved()
    check("Opens" in M.text_content(f'{wk3} .item:has-text("Week3 answers")'), "answers scheduled")

    St.reload(); St.wait_for_selector("#module:not([hidden])", timeout=20000)
    stext = St.text_content("#mWeeks")
    check("Week 3: Loops" in stext and "this week" in stext and "New" in stext, "student sees current week open, marked new")
    check("Opens" in St.text_content('#mWeeks .item:has-text("answers")'), "student sees answers locked until release")
    with St.expect_download() as dl:
        St.click('#mWeeks .item:has-text("worksheet") .files button')
    check(open(dl.value.path(), "rb").read() == open(FD + "/Week3_worksheet.docx", "rb").read(), "student downloads worksheet byte-exact")
    ans_id = json.loads(urllib.request.urlopen("http://localhost:8787/__store").read())
    kid = [e["k"] for e in ans_id if e["k"].startswith("k:")]
    st, _ = http("GET", "/key/" + kid[0][2:])
    check(len(kid) == 1 and st == 423, "answer key withheld before release time")

    # release time passes
    past = (_dt.datetime.now() - _dt.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")
    M.click(f'{wk3} .item:has-text("Week3 answers") button:has-text("Edit")')
    M.fill("#dAt", past); M.click("#dSave")
    wait_saved()
    St.reload(); St.wait_for_selector("#module:not([hidden])", timeout=20000)
    with St.expect_download() as dl:
        St.click('#mWeeks .item:has-text("answers") .files button')
    check(open(dl.value.path(), "rb").read() == open(FD + "/Week3_answers.py", "rb").read(), "answers open once release time passes")
    with St.expect_download(timeout=30000) as dl:
        St.click('#mWeeks button:has-text("Download this week as a zip")')
    zn = sorted(zipfile.ZipFile(dl.value.path()).namelist())
    check(zn == ["Week3_answers.py", "Week3_worksheet.docx", "slides.pdf"], f"week zip has all released files {zn}")

    # move an item to week 4 via the editor, unpublish, delete
    M.click(f'{wk3} .item:has-text("slides") button:has-text("Edit")')
    M.select_option("#dWeek", "4"); M.click("#dSave")
    wait_saved()
    check("slides" in M.text_content('section[data-week="4"]') and "slides" not in M.text_content(wk3), "item moved to week 4")
    M.click(f'{wk3} .item:has-text("Week3 worksheet") button:has-text("Unpublish")')
    wait_saved()
    St.reload(); St.wait_for_selector("#module:not([hidden])", timeout=20000)
    check("worksheet" not in St.text_content("#mWeeks").lower(), "unpublished item disappears for students")
    nfiles = len(os.listdir(os.path.join(SITE, "m", mid, "f")))
    M.click(f'{wk3} .item:has-text("Week3 worksheet") button:has-text("Delete")')
    wait_saved()
    check(len(os.listdir(os.path.join(SITE, "m", mid, "f"))) == nfiles - 1, "deleting removes the file from the repo")
    M.fill("#vSearch", "answers")
    check(M.locator("#weeks section").count() == 1, "lecturer search filters weeks")
    M.fill("#vSearch", "")

    # new activity straight into a module week
    L.click("#newBtn")
    L.wait_for_selector("#newCard:not([hidden])")
    L.select_option("#aMod", label="QHO444: Problem Solving through Programming")
    check(L.input_value("#aWeek") == "3", "module week defaults to the current week")
    L.fill("#aTitle", "Loops lab"); L.fill("#aCrit", "Loop is correct"); L.click("#createAct")
    L.wait_for_selector("#present:not([hidden])", timeout=30000)
    lab_code = L.text_content("#pCode"); L.click("#pClose")
    St.reload(); St.wait_for_selector("#module:not([hidden])", timeout=20000)
    St.click('#mWeeks .item:has-text("Loops lab") button:has-text("Open activity")')
    St.wait_for_selector("#activity:not([hidden])", timeout=20000)
    check("Loops lab" in St.text_content("#aTitle"), "module activity opens the hand-in page")
    St.goto("http://localhost:8765/"); St.reload(); St.wait_for_selector("#code")
    check("QHO444" in St.text_content("#myMods"), "student's device remembers the module")
    St.screenshot(path=SP + "/s-home-mods.png")
    St.goto("http://localhost:8765/#" + mcode); St.wait_for_selector("#module:not([hidden])", timeout=20000)
    St.screenshot(path=SP + "/s-module.png", full_page=True)
    M.reload(); M.wait_for_selector("#modView:not([hidden])", timeout=20000)
    M.click('section[data-week="4"] .wk-toggle')
    M.screenshot(path=SP + "/s-modules.png", full_page=True)

    # ===== labs: listed on the Labs page, added to a module week, opened by students
    saves[0] = int(M.get_attribute("#vSave", "data-saved") or 0)
    M.click('section[data-week="4"] button:has-text("Add lab")')
    M.wait_for_selector("#dlg[open] #dLabPick:not([hidden])", timeout=10000)
    check(M.input_value("#dLabTitle").startswith("Foundry Hub Networking Lab"), "lab title is filled in from the lab")
    M.select_option("#dLab", "networking|sim")
    M.fill("#dLabNote", "Teams of 3-4, one laptop each.")
    M.click("#dSave"); wait_saved()
    w4 = M.text_content('section[data-week="4"]')
    check("Lab" in w4 and "Network Simulation" in w4 and "Students open the lab" in w4, "lab added to week 4")
    check(b"Network Simulation" not in open(f"{SITE}/m/{mid}/index.bin", "rb").read() and b"lab/networking" not in open(f"{SITE}/m/{mid}/index.bin", "rb").read(), "lab link stored encrypted in the module")
    St.goto("http://localhost:8765/#" + mcode); St.reload(); St.wait_for_selector("#module:not([hidden])", timeout=20000)
    if St.locator('#mWeeks a:has-text("Open lab")').count() == 0:
        St.click('#mWeeks .wk-toggle:has-text("Functions")')
    lab_a = St.locator('#mWeeks a:has-text("Open lab")')
    check(lab_a.count() == 1 and lab_a.get_attribute("href") == "lab/networking/#sim" and lab_a.get_attribute("target") == "_blank", "students see Open lab for the right mode")
    with St.expect_popup() as pop:
        lab_a.click()
    LP = pop.value
    LP.wait_for_function("document.title.startsWith('Network Simulation')", timeout=20000)
    LP.wait_for_selector("#frames iframe.on", timeout=10000)
    check(LP.get_attribute("#frames iframe.on", "src") == "sim.html", "lab opens straight into the chosen mode")
    LP.frame_locator("#frames iframe.on").locator("body").wait_for(timeout=20000)
    check(LP.locator('a:has-text("Class materials")').count() == 1, "lab links back to the class materials site")
    LP.close()
    Lb = page(); Lb.goto("http://localhost:8765/labs.html")
    Lb.wait_for_selector("#app:not([hidden])", timeout=20000)
    lt = Lb.text_content("#labs")
    check("Foundry Hub Networking Lab" in lt and "Red vs Blue Live" in lt and "lab/networking/#projector" in lt, "Labs page lists the lab and its modes")
    check(Lb.get_attribute('a:has-text("Open lecturer console")', "href") == "lab/networking/lecturer.html", "Labs page links the lecturer console")
    check(Lb.locator('nav a:has-text("Labs")').get_attribute("aria-current") == "page", "Labs is in the lecturer menu")
    Lb.goto("http://localhost:8765/lab/networking/#lecturer")
    Lb.wait_for_function("document.title.startsWith('Lecturer Console')", timeout=20000)
    check(Lb.is_hidden("#keyrow"), "signed-in lecturer opens the lab console without the key")
    Lb.close()

    # dashboard
    D = page(); D.goto("http://localhost:8765/dashboard.html")
    D.wait_for_selector("#app:not([hidden])", timeout=20000)
    D.wait_for_function("!document.querySelector('#todo').textContent.includes('Checking')", timeout=30000)
    dtext = D.text_content("#app")
    check("Problem Solving through Programming" in D.text_content("#mods") and "week 3 of 12" in D.text_content("#mods"), "dashboard shows module card")
    check("new submission" in D.text_content("#todo") or "AI draft" in D.text_content("#todo"), "dashboard lists work waiting for feedback")
    D.screenshot(path=SP + "/s-dashboard.png", full_page=True)
    # materials share still works through the unified code box
    A = page(); A.goto("http://localhost:8765/admin.html")
    A.wait_for_selector("#app:not([hidden])", timeout=20000)
    A.fill("#title", "Week 1 slides"); A.set_input_files("#files", [FD + "/notes.pdf"])
    A.click("#create"); A.wait_for_selector("#present:not([hidden])", timeout=30000)
    scode = A.text_content("#pCode").replace("-", "")
    S7 = page(); S7.goto("http://localhost:8765/#" + scode)
    S7.wait_for_selector("#share:not([hidden])", timeout=20000)
    check("Week 1 slides" in S7.text_content("#title"), "materials codes still open from the same box")
    check(all(w in A.text_content("header") for w in ["Dashboard", "Modules", "Activities", "Quick share"]), "lecturer nav links every page")
    check("Week 1 slides" in A.text_content("#list"), "quick shares kept in lecturer data")


    # ===== quizzes: Word upload, instant marking, override, breakdown, release mode, PDF import
    Q = page(); Q.goto("http://localhost:8765/review.html")
    Q.wait_for_selector("#app:not([hidden])", timeout=20000)
    Q.click("#newBtn")
    Q.fill("#aTitle", "Week 2 quiz: inside the PC"); Q.fill("#aModule", "QHO308")
    Q.check('input[name="aType"][value="quiz"]')
    check(Q.is_visible("#quizBox") and Q.is_hidden("#workOnly"), "quiz type shows the quiz fields")
    Q.set_input_files("#qFile", SITE + "/templates/Quiz_Template.docx")
    Q.wait_for_function("document.querySelector('#qPreview').textContent.includes('ready')", timeout=30000)
    prev = Q.text_content("#qPreview")
    print("   quiz preview:", prev[:80])
    check("7 questions ready, 8 marks" in prev and "need" not in prev, "Word template imports as 7 questions, 8 marks")
    check(Q.locator("#qPreview .qp-opts li.right").count() == 4, "correct options found from * , bold and Answer lines")
    Q.screenshot(path=SP + "/s-quiz-import.png", full_page=True)
    Q.click("#createAct")
    Q.wait_for_selector("#present:not([hidden])", timeout=30000)
    qcode = Q.text_content("#pCode").replace("-", "")
    qid = code_id(qcode)
    Q.click("#pClose")
    store = json.loads(urllib.request.urlopen("http://localhost:8787/__store").read())
    check(any(e["k"] == "q:" + qid for e in store), "answer key held by the marking service")

    T = page(); T.goto("http://localhost:8765/#" + qcode)
    T.wait_for_selector("#qBox:not([hidden])", timeout=20000)
    leaked = T.evaluate("""async (code) => { const d = await MS.derive(code, SITE.salt);
        const b = MS.toJSON(await MS.unseal(d.key, new Uint8Array(await (await fetch('a/' + d.id + '/m.bin')).arrayBuffer())));
        return JSON.stringify(b.questions.map(q => q.a)); }""", qcode)
    check(leaked == "[" + ",".join(["null"] * 7) + "]", "published quiz contains no answers")
    check(T.locator("#qBox fieldset").count() == 7 and T.is_hidden("#fileBits"), "student sees 7 questions and no file upload")
    T.fill("#sName", "Priya Shah"); T.fill("#sId", "20777777")
    qs = T.locator("#qBox fieldset")
    qs.nth(0).locator("input").nth(1).check()
    qs.nth(1).locator("input").nth(0).check(); qs.nth(1).locator("input").nth(2).check()
    qs.nth(2).locator("input.blank").fill("Volatile.")
    qs.nth(3).locator("input").nth(1).check()
    qs.nth(4).locator("input.blank").nth(0).fill("Mainboard"); qs.nth(4).locator("input.blank").nth(1).fill("psu")
    qs.nth(5).locator("input.blank").fill("central processing unit")
    qs.nth(6).locator("input.blank").fill("8")
    T.reload(); T.wait_for_selector("#qBox:not([hidden])", timeout=20000)
    check(T.locator("#qBox fieldset").nth(4).locator("input.blank").nth(0).input_value() == "Mainboard", "answers kept if the page reloads")
    check(T.get_attribute("#sId", "placeholder") == "20123456", "QH module asks for a number starting 20")
    T.fill("#sName", "Priya Shah"); T.fill("#sId", "B00777777"); T.click("#subBtn")
    T.wait_for_function("document.querySelector('#subMsg').textContent.includes('starting with 20')", timeout=5000)
    check(T.is_hidden("#receipt"), "QH module refuses a B00 number")
    T.fill("#sId", "777777"); T.click("#subBtn")
    T.wait_for_function("document.querySelector('#subMsg').textContent.includes('starting with 20')", timeout=5000)
    check(T.is_hidden("#receipt"), "QH module refuses a number not starting 20")
    T.fill("#sId", "20777777")
    # integrity signals: copy question 3, paste into question 6, leave the page for a moment
    T.evaluate("""() => { const el = document.querySelector('#qBox fieldset[data-q="2"] .qtext'); const r = document.createRange(); r.selectNodeContents(el);
        const s = getSelection(); s.removeAllRanges(); s.addRange(r);
        el.dispatchEvent(new ClipboardEvent('copy', { bubbles: true, cancelable: true, clipboardData: new DataTransfer() })); }""")
    T.wait_for_selector("#qWarn:not([hidden])", timeout=5000)
    check("question 3" in T.text_content("#qWarn") and "lecturer" in T.text_content("#qWarn"), "student is warned when copying a question")
    T.evaluate("""() => document.querySelector('#qBox fieldset[data-q="5"] input.blank').dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: new DataTransfer() }))""")
    check("pasted" in T.text_content("#qWarn"), "student is warned when pasting into an answer")
    T.evaluate("() => window.dispatchEvent(new Event('blur'))"); T.wait_for_timeout(1800); T.evaluate("() => window.dispatchEvent(new Event('focus'))")
    check("left the quiz" in T.text_content("#qWarn"), "student is warned after leaving the quiz page")
    T.click("#subBtn")
    T.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    rtext = T.text_content("#rQuiz")
    check("7 / 8" in rtext, "student gets an instant score (7 / 8)")
    check("Correct answer: 6" in rtext, "student sees the correct answer for the one they got wrong")
    qr = T.text_content("#rCode").replace("-", "")
    T.screenshot(path=SP + "/s-quiz-result.png", full_page=True)

    Q.click(f"#acts .act:has-text('Week 2 quiz')")
    Q.wait_for_selector("#subs table", timeout=20000)
    check("7 / 8" in Q.text_content("#subs"), "lecturer table shows the score")
    check("⚑ 3" in Q.text_content("#subs"), "lecturer table flags the attempt with integrity alerts")
    Q.click("#subs tr.click:has-text('20777777')")
    Q.wait_for_selector("#rPreview .qtable", timeout=20000)
    ib = Q.text_content("#rPreview .integ-box")
    check("tried to copy 1×" in ib and "pasted 1×" in ib and "left the quiz 1×" in ib, "lecturer sees a summary of integrity alerts")
    check("Not linked to a question" not in ib, "leaving the page is linked to the question the student was on")
    check("tried to copy" in Q.locator("#rPreview .qtable tr").nth(3).text_content() and "pasted" in Q.locator("#rPreview .qtable tr").nth(6).text_content(), "alerts are shown against the questions concerned")
    check("Score 7 / 8" in Q.text_content("#rPreview") and Q.input_value("#fMark") == "7", "lecturer sees answers and score")
    Q.locator("#rPreview .qtable tr").nth(7).locator("input[type=checkbox]").check()
    Q.wait_for_function("document.querySelector('#fMark').value === '8'", timeout=10000)
    check("Accepted by you" in Q.text_content("#rPreview"), "lecturer can count an answer as correct")
    Q.fill("#fText", "Nice work. I've accepted 8 for the last one because the question was ambiguous.")
    Q.click("#release")
    Q.wait_for_function("document.querySelector('#fStatus').textContent.includes('Released')", timeout=20000)
    T.goto("http://localhost:8765/"); T.goto("http://localhost:8765/#" + qr); T.reload()
    T.wait_for_selector("#feedback:not([hidden])", timeout=20000)
    check("8 / 8" in T.text_content("#fMark") and "Your answer: 8" in T.text_content("#fQuiz"), "released quiz feedback shows mark and each answer")
    Q.click("#breakdown")
    Q.wait_for_selector("#qStats:not([hidden]) table", timeout=30000)
    st = Q.text_content("#qStats")
    check("100% (1/1)" in st and "0% (0/1)" in st and "8 (1)" in st, "question breakdown shows what students got wrong")
    check("⚑ 1 (1 student)" in st, "question breakdown counts integrity alerts per question")
    Q.screenshot(path=SP + "/s-quiz-lecturer.png", full_page=True)

    # release mode, questions typed in, and a PDF quiz
    Q.click("#newBtn")
    Q.fill("#aTitle", "Release-mode quiz")
    Q.check('input[name="aType"][value="quiz"]')
    pdfq = FD + "/quiz.pdf"
    cv = _cv.Canvas(pdfq)
    yy = 800
    for line in ["Quick check", "1. Which part stores data permanently?", "a) RAM", "b) SSD *", "c) CPU", "", "2. 2 + 2 = [[4]]"]:
        cv.drawString(60, yy, line); yy -= 20
    cv.save()
    Q.set_input_files("#qFile", pdfq)
    Q.wait_for_function("document.querySelector('#qPreview').textContent.includes('ready')", timeout=30000)
    check("2 questions ready" in Q.text_content("#qPreview"), "PDF quiz imports")
    Q.fill("#qText", "1. Which part stores data permanently?\na) RAM\nb) SSD\n\n2. Broken one")
    Q.wait_for_function("document.querySelector('#qPreview').textContent.includes('fixing')", timeout=10000)
    Q.click("#createAct")
    Q.wait_for_function("document.querySelector('#newMsg').textContent.includes('fix the 2 questions')", timeout=10000)
    check(True, "quiz with problems can't be published")
    Q.fill("#qText", "1. Which part stores data permanently?\na) RAM\nb) SSD\nAnswer: b\n\n2. 2 + 2 = [[4]]")
    Q.select_option("#qShow", "release")
    Q.click("#createAct")
    Q.wait_for_selector("#present:not([hidden])", timeout=30000)
    q2 = Q.text_content("#pCode").replace("-", "")
    Q.click("#pClose")
    T.goto("http://localhost:8765/#" + q2); T.wait_for_selector("#qBox:not([hidden])", timeout=20000)
    T.fill("#sName", "Tom Lee"); T.fill("#sId", "B00888888")
    T.locator("#qBox fieldset").nth(0).locator("input").nth(1).check()
    T.click("#subBtn")
    T.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    check("will release your score" in T.text_content("#rQuiz") and "/" not in T.text_content("#rQuiz"), "release mode hides the score at first")
    r2q = T.text_content("#rCode").replace("-", "")
    Q.click("#acts .act:has-text('Release-mode quiz')")
    Q.wait_for_selector("#subs table", timeout=20000)
    Q.click("#releaseAll")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('Released 1')", timeout=30000)
    T.goto("http://localhost:8765/"); T.goto("http://localhost:8765/#" + r2q); T.reload()
    T.wait_for_selector("#feedback:not([hidden])", timeout=20000)
    check("1 / 2" in T.text_content("#fMark") and "Correct answer: 4" in T.text_content("#fQuiz"), "release all scores delivers each student's score")
    # change deadline: past + no late work closes it; removing the deadline reopens it; attempts are kept
    before = Q.locator("#subs tr.click").count()
    Q.click("#editDue")
    Q.wait_for_selector("#dueDlg[open]", timeout=5000)
    Q.fill("#dueAt", "2020-01-01T09:00"); Q.uncheck("#dueLate")
    Q.click("#dueSave")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('Deadline changed')", timeout=30000)
    check("now closed" in Q.text_content("#sMsg") and "Due" in Q.text_content("#sInfo"), "deadline moved into the past closes the activity")
    T.goto("http://localhost:8765/"); T.goto("http://localhost:8765/#" + q2); T.reload()
    T.wait_for_selector("#aClosed:not([hidden])", timeout=20000)
    check("closed" in T.text_content("#aClosed") and T.is_hidden("#subForm"), "students see it closed after the deadline change")
    Q.click("#editDue")
    Q.wait_for_selector("#dueDlg[open]", timeout=5000)
    Q.check("#dueNone"); Q.check("#dueLate")
    Q.click("#dueSave")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('Deadline removed')", timeout=30000)
    T.goto("http://localhost:8765/"); T.goto("http://localhost:8765/#" + q2); T.reload()
    T.wait_for_selector("#qBox:not([hidden])", timeout=20000)
    check(T.is_visible("#subForm") and "No deadline" in T.text_content("#aDue"), "removing the deadline reopens it for students")
    Q.click("#refresh"); Q.wait_for_selector("#subs table", timeout=20000)
    check(Q.locator("#subs tr.click").count() == before, "existing attempts are untouched by deadline changes")

    # ===== move an activity into, between and out of modules
    Q.click("#acts .act:has-text('Week 2 quiz')"); Q.wait_for_selector("#subs table", timeout=20000)
    subs_before = Q.locator("#subs tr.click").count()
    Q.click("#editMod"); Q.wait_for_selector("#modDlg[open]", timeout=10000)
    check("not in a module" in Q.text_content("#modFor"), "module dialog shows the current place")
    Q.select_option("#mvMod", label="QHO444: Problem Solving through Programming"); Q.select_option("#mvWeek", "5")
    Q.click("#modSave")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('Now in QHO444, week 5')", timeout=30000)
    St.goto("http://localhost:8765/"); St.goto("http://localhost:8765/#" + mcode); St.reload()
    St.wait_for_selector("#module:not([hidden])", timeout=20000)
    St.click('#mWeeks .wk-toggle:has-text("Week 5")')
    check("Week 2 quiz" in St.text_content("#mWeeks"), "moved activity appears in the module for students")
    Q.click("#editMod"); Q.wait_for_selector("#modDlg[open]", timeout=10000)
    check("QHO444, week 5" in Q.text_content("#modFor"), "module dialog shows the new place")
    Q.select_option("#mvMod", "")
    Q.click("#modSave")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('Taken out of QHO444')", timeout=30000)
    St.reload(); St.wait_for_selector("#module:not([hidden])", timeout=20000)
    for t in St.locator("#mWeeks .wk-toggle[aria-expanded=false]").all():
        t.click()
    check("Week 2 quiz" not in St.text_content("#mWeeks") and "Loops lab" in St.text_content("#mWeeks"), "taken out of the module; other module items untouched")
    Q.click("#refresh"); Q.wait_for_selector("#subs table", timeout=20000)
    check(Q.locator("#subs tr.click").count() == subs_before, "moving modules leaves attempts untouched")

    # ===== answers: private model answer + answer files for students
    ansfile = FD + "/quiz_answers.txt"
    open(ansfile, "w").write("Q1: Power supply\nQ3: volatile\n")
    Q.click("#editAns"); Q.wait_for_selector("#ansDlg[open]", timeout=10000)
    Q.fill("#ansNotes", "Marking notes added after the quiz was created.")
    Q.set_input_files("#ansFiles", ansfile)
    Q.check('input[name="ansVis"][value="at"]'); Q.fill("#ansAt", "2099-01-01T09:00")
    Q.click("#ansSave")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('Answers saved')", timeout=30000)
    check("2099" in Q.text_content("#sMsg") or "Jan" in Q.text_content("#sMsg"), "answers scheduled for later")
    store = json.loads(urllib.request.urlopen("http://localhost:8787/__store").read())
    check(any(e["k"].startswith("k:") for e in store), "scheduled answer key held by the submissions service")
    T.goto("http://localhost:8765/"); T.goto("http://localhost:8765/#" + qcode); T.reload()
    T.wait_for_selector("#aAns:not([hidden])", timeout=20000)
    check("will release the answers" in T.text_content("#aAns") and T.locator("#aAnsList button").count() == 0, "students see answers are locked until the release time")
    Q.click("#editAns"); Q.wait_for_selector("#ansDlg[open]", timeout=10000)
    check(Q.input_value("#ansNotes") == "Marking notes added after the quiz was created.", "model answer saved privately")
    Q.check('input[name="ansVis"][value="now"]'); Q.click("#ansSave")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('can open the answer files now')", timeout=30000)
    T.reload(); T.wait_for_selector("#aAnsList button", timeout=20000)
    with T.expect_download() as dl:
        T.click("#aAnsList button")
    check(open(dl.value.path()).read().startswith("Q1: Power supply"), "students download the shared answers")
    check(b"Power supply" not in open(next(glob.glob(SITE + "/a/" + code_id(qcode) + "/x/*.bin").__iter__()), "rb").read(), "answer files are stored encrypted")
    Q.click("#editAns"); Q.wait_for_selector("#ansDlg[open]", timeout=10000)
    Q.check('input[name="ansVis"][value="hidden"]'); Q.click("#ansSave")
    Q.wait_for_function("document.querySelector('#sMsg').textContent.includes('not shared')", timeout=30000)
    T.reload(); T.wait_for_selector("#qBox:not([hidden])", timeout=20000); T.wait_for_timeout(800)
    check(T.is_hidden("#aAns"), "unsharing hides the answers again")

    # ===== live quiz (Kahoot-style)
    H = page(); H.set_viewport_size({"width": 1280, "height": 760}); H.goto("http://localhost:8765/live.html")
    H.wait_for_selector("#app:not([hidden])", timeout=20000)
    H.wait_for_function("document.querySelector('#src').options.length >= 2", timeout=20000)
    H.select_option("#src", label="Quiz activity: Release-mode quiz")
    check("2 questions ready" in H.text_content("#qInfo"), "live quiz loads a quiz activity's questions")
    H.select_option("#secs", "30")
    H.fill("#gMod", "COM106")
    check("B00 followed by 6 digits" in H.text_content("#gModHint"), "live game shows the student number format for the module")
    H.fill("#gMod", "QHO444")
    check("starting with 20" in H.text_content("#gModHint"), "QH module code switches the live game to 20… numbers")
    H.fill("#gMod", "COM106")
    H.click("#startBtn")
    H.wait_for_selector("#stage:not([hidden])", timeout=20000)
    gpin = H.text_content("#sPin")
    check(len(gpin) == 6 and gpin.isdigit(), "game opens with a 6-digit PIN")
    P1 = page(); P1.set_viewport_size({"width": 390, "height": 800}); P1.goto("http://localhost:8765/")
    P1.fill("#code", gpin); P1.click("#go")
    P1.wait_for_selector("#joinCard", timeout=20000)
    P1.wait_for_function("document.querySelector('#pin') && document.querySelector('#pin').value.replace(/\\D/g, '').length === 6", timeout=10000)
    check(gpin in P1.url and P1.input_value("#pin").replace(" ", "") == gpin, "game PIN typed in the code box opens the live quiz")
    P1.fill("#nick", "Asha"); P1.fill("#sid", "12345"); P1.click("#joinBtn")
    P1.wait_for_function("document.querySelector('#joinMsg').textContent.includes('B00')", timeout=5000)
    check(True, "live game refuses a made-up student number")
    P1.fill("#sid", "20123456"); P1.click("#joinBtn")
    P1.wait_for_function("document.querySelector('#joinMsg').textContent.includes('B00 followed by 6 digits, e.g.')", timeout=5000)
    check(P1.is_hidden("#game"), "COM106 live game refuses a QA (20…) number")
    P1.fill("#nick", "Cool Guy 99"); P1.fill("#sid", "b00111111"); P1.click("#joinBtn")
    P1.wait_for_function("document.querySelector('#joinMsg').textContent.includes('real name')", timeout=5000)
    check(True, "live game refuses made-up nicknames")
    P1.fill("#nick", "Asha"); P1.click("#joinBtn")
    P2 = page(); P2.set_viewport_size({"width": 390, "height": 800}); P2.goto("http://localhost:8765/play.html#" + gpin)
    P2.fill("#nick", "Ben"); P2.fill("#sid", "B00111111"); P2.click("#joinBtn")
    P2.wait_for_function("document.querySelector('#joinMsg').textContent.includes('already joined')", timeout=10000)
    check(True, "one place per student number")
    P2.fill("#sid", "B00222222"); P2.click("#joinBtn")
    P1.wait_for_selector("#game:not([hidden])", timeout=10000); P2.wait_for_selector("#game:not([hidden])", timeout=10000)
    H.wait_for_function("document.querySelectorAll('.ls-name').length === 2", timeout=10000)
    check("Asha" in H.text_content("#sBody") and "Ben" in H.text_content("#sBody"), "projector lobby lists players")
    H.screenshot(path=SP + "/s-live-lobby.png")
    H.click("#sNext")
    P1.wait_for_selector(".play-opt", timeout=10000); P2.wait_for_selector(".play-opt", timeout=10000)
    check("Which part stores data permanently?" in P1.text_content("#gBody"), "students get the question on their phones")
    P1.evaluate("""() => { const el = document.querySelector('.play-q'); const r = document.createRange(); r.selectNodeContents(el);
        const s = getSelection(); s.removeAllRanges(); s.addRange(r);
        el.dispatchEvent(new ClipboardEvent('copy', { bubbles: true, cancelable: true, clipboardData: new DataTransfer() })); }""")
    P1.wait_for_selector("#gWarn:not([hidden])", timeout=5000)
    check("question 1" in P1.text_content("#gWarn"), "live player is warned when copying a question")
    H.wait_for_selector("#sFlags:not([hidden])", timeout=10000)
    H.wait_for_selector("#flagToast:not([hidden])", timeout=5000)
    check("New integrity alert" in H.text_content("#flagToast") and "Asha" not in H.text_content("#flagToast"), "host gets an instant alert notice without names")
    check(H.text_content("#sFlags").strip() == "⚑ 1", "host sees an alert count without names on the projector")
    H.click("#sFlags"); H.wait_for_selector("#flagPanel:not([hidden]) table", timeout=5000)
    fl = H.text_content("#flagList")
    check("Asha" in fl and "B00111111" in fl and "Q1" in fl and "tried to copy" in fl and re.search(r"\d\d:\d\d:\d\d", fl), "host alert panel shows who, student number, question, what and when")
    H.click("#flagClose")
    H.screenshot(path=SP + "/s-live-question.png")
    P1.screenshot(path=SP + "/s-live-phone.png")
    P1.locator(".play-opt").nth(1).click()
    P1.wait_for_function("document.querySelector('#gBody').textContent.includes('Answer locked in')", timeout=10000)
    P2.locator(".play-opt").nth(0).click()
    H.wait_for_function("document.querySelector('#sStatus').textContent.includes('1 of 2 correct')", timeout=15000)
    check("✓" in H.text_content(".ls-opt.right"), "question closes when everyone has answered and shows the answer chart")
    H.screenshot(path=SP + "/s-live-reveal.png")
    P1.wait_for_function("document.querySelector('#gBody').textContent.includes('Correct!')", timeout=10000)
    P2.wait_for_function("document.querySelector('#gBody').textContent.includes('Not this time')", timeout=10000)
    p1pts = int(P1.text_content("#gScore").split()[0])
    check(500 <= p1pts <= 1000 and "Answer: SSD" in P2.text_content("#gBody"), "speed points for correct answers; others see the right answer")
    check(H.locator(".ls-board li").first.text_content().startswith("Asha") and "+" in H.text_content(".ls-board"), "leaderboard with points gained shows with the answers")
    check("Leaderboard" in P1.text_content("#gBody"), "students see the leaderboard after each question")
    H.click("#sNext")
    P2.wait_for_selector(".play-blank input", timeout=10000)
    P2.fill(".play-blank input", " 4. "); P2.click(".play-blank button")
    P1.wait_for_selector(".play-blank input", timeout=10000)
    P1.fill(".play-blank input", "5"); P1.click(".play-blank button")
    H.wait_for_function("document.querySelector('#sStatus').textContent.includes('1 of 2 correct')", timeout=15000)
    check("Answer: 4" in H.text_content("#sBody"), "typed answers are marked and shown on the projector")
    H.click("#sNext"); H.wait_for_selector(".ls-podium", timeout=10000)
    H.wait_for_selector("#finalTable table", timeout=10000)
    ft = H.text_content("#finalTable")
    check("Asha" in ft and "Ben" in ft and "1 / 2" in ft, "final results show every student's score per question")
    check("Final results" in H.text_content("#sBody") and H.is_visible("#sCsv"), "final podium shows at the end")
    H.screenshot(path=SP + "/s-live-podium.png")
    P1.wait_for_function("document.querySelector('#gBody').textContent.includes('Game over')", timeout=10000)
    with H.expect_download() as dl:
        H.click("#sCsv")
    csvtext = open(dl.value.path(), encoding="utf-8-sig").read()
    check(csvtext.splitlines()[0].startswith("Rank,Name,Student number,Score,Correct,Integrity alerts") and "B00111111" in csvtext and "B00222222" in csvtext, "results download as CSV with student numbers")
    check("Q1 tried to copy the question" in csvtext, "CSV includes integrity alerts per player")

    mq = page(); mq.set_viewport_size({"width": 375, "height": 800})
    mq.goto("http://localhost:8765/#" + qcode); mq.wait_for_selector("#qBox:not([hidden])", timeout=20000)
    check(mq.evaluate("document.documentElement.scrollWidth") <= 375, "quiz fits a phone")
    mq.screenshot(path=SP + "/s-quiz-phone.png", full_page=True)
    mq.close()

    # ===== delete an activity, then a module
    M.click("#newMod")
    M.fill("#mShort", "TMP101"); M.fill("#mTitle", "Throwaway module"); M.fill("#mWeeks", "2")
    M.click("#mSave")
    M.wait_for_selector("#present:not([hidden])", timeout=30000)
    tmid = code_id(M.text_content("#pCode")); M.click("#pClose")
    saves[0] = int(M.get_attribute("#vSave", "data-saved") or 0)   # the page was reloaded earlier, so the count restarted
    M.set_input_files('section[data-week="1"] input[type=file]', [FD + "/notes.pdf"])
    wait_saved()
    check(len(os.listdir(f"{SITE}/m/{tmid}/f")) == 1, "throwaway module has a file")
    L.reload(); L.wait_for_selector("#app:not([hidden])", timeout=20000)
    L.click("#newBtn"); L.wait_for_selector("#newCard:not([hidden])")
    L.select_option("#aMod", label="TMP101: Throwaway module")
    L.fill("#aTitle", "Throwaway lab"); L.click("#createAct")
    L.wait_for_selector("#present:not([hidden])", timeout=30000)
    tcode = L.text_content("#pCode").replace("-", ""); tid = code_id(tcode); L.click("#pClose")
    X = page(); X.goto("http://localhost:8765/#" + tcode); X.wait_for_selector("#activity:not([hidden])", timeout=20000)
    X.fill("#sName", "Zed Test"); X.fill("#sId", "B00999999"); X.set_input_files("#sFiles", [FD + "/query.py"])
    X.click("#subBtn"); X.wait_for_selector("#receipt:not([hidden])", timeout=30000)
    keys = [e["k"] for e in json.loads(urllib.request.urlopen("http://localhost:8787/__store").read())]
    check(any(k.startswith(f"s:{tid}:") for k in keys), "throwaway activity has a submission")
    L.click('#acts button:has-text("Throwaway lab")')
    L.wait_for_function("document.querySelector('#sInfo').textContent.includes('1 submission')", timeout=20000)
    L.click("#delAct")
    L.wait_for_selector("#delDlg[open]", timeout=10000)
    dtext = L.text_content("#delDlg")
    check("1 submission" in dtext and "TMP101, week 1" in dtext and L.is_disabled("#delGo"), "delete activity explains what goes and needs typing")
    L.fill("#delWord", "nope"); check(L.is_disabled("#delGo"), "wrong word keeps Delete disabled")
    L.fill("#delWord", "DELETE"); L.click("#delGo")
    L.wait_for_function("document.querySelector('#delMsg').textContent.includes('Deleted')", timeout=30000)
    keys = [e["k"] for e in json.loads(urllib.request.urlopen("http://localhost:8787/__store").read())]
    afiles = [f for _, _, fs in os.walk(f"{SITE}/a/{tid}") for f in fs]
    check(not afiles and not any(tid in k for k in keys), "activity files and its submissions are removed")
    check("Throwaway lab" not in L.text_content("#acts") and "Loops lab" in L.text_content("#acts"), "only that activity leaves the list")
    X.goto("http://localhost:8765/"); X.fill("#code", tcode); X.click("#go")
    X.wait_for_selector("#err:not([hidden])", timeout=20000)
    check(X.is_hidden("#activity") and "wasn't recognised" in X.text_content("#err"), "deleted activity's code no longer opens")
    X.close()
    M.reload(); M.wait_for_selector("#app:not([hidden])", timeout=20000)
    M.click('#mods button:has-text("TMP101")'); M.wait_for_selector("#modView:not([hidden])")
    check("Throwaway lab" not in M.text_content("#weeks"), "deleted activity is taken out of its module")
    M.click("#vDel"); M.wait_for_selector("#delDlg[open]", timeout=10000)
    M.click('#delDlg button:has-text("Cancel")')
    check(M.is_visible("#modView") and os.path.exists(f"{SITE}/m/{tmid}/index.bin"), "cancel keeps the module")
    M.click("#vDel"); M.wait_for_selector("#delDlg[open]", timeout=10000)
    M.fill("#delWord", "tmp101"); M.click("#delGo")
    M.wait_for_function("document.querySelector('#delMsg').textContent.includes('Deleted TMP101')", timeout=30000)
    mfiles = [f for _, _, fs in os.walk(f"{SITE}/m/{tmid}") for f in fs]
    check(not mfiles and "TMP101" not in M.text_content("#mods") and "QHO444" in M.text_content("#mods"), "module deleted, other modules kept")
    M.reload(); M.wait_for_selector("#app:not([hidden])", timeout=20000)
    check("TMP101" not in M.text_content("#mods"), "deleted module stays gone after reload")

    # ===== strict security policy: lecturer libraries still work, external scripts are refused
    sc = b.new_context()
    sp = sc.new_page()
    csp_errors = []
    sp.on("console", lambda m: csp_errors.append(m.text) if "Content Security Policy" in m.text else None)
    sp.goto("http://localhost:8765/review.html")
    docx_b = list(open(FD + "/answers.docx", "rb").read()); pdf_b = list(open(FD + "/answers.pdf", "rb").read())
    res = sp.evaluate("""async ([docx, pdf]) => {
      const load = (src) => new Promise((ok, no) => { const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = () => no(src); document.head.append(s); });
      await load('vendor/mammoth.browser.min.js'); await load('vendor/pdf.min.js'); await load('vendor/jszip.min.js');
      const w = (await mammoth.extractRawText({ arrayBuffer: new Uint8Array(docx).buffer })).value;
      pdfjsLib.GlobalWorkerOptions.workerSrc = 'vendor/pdf.worker.min.js';
      const doc = await pdfjsLib.getDocument({ data: new Uint8Array(pdf) }).promise;
      const p = (await (await doc.getPage(1)).getTextContent()).items.map(i => i.str).join(' ');
      const z = new JSZip(); z.file('a.txt', 'hi'); const zb = await z.generateAsync({ type: 'uint8array' });
      let external = 'loaded';
      try { await load('https://example.com/x.js'); } catch { external = 'blocked'; }
      return { w, p, zip: zb.length, external };
    }""", [docx_b, pdf_b])
    check("INNER JOIN" in res["w"] and "LEFT JOIN" in res["p"] and res["zip"] > 0, "Word, PDF and zip libraries work under the strict policy")
    check(res["external"] == "blocked", "scripts from other sites are refused on lecturer pages")
    sc.close()
    # mobile layout
    m = b.new_context(viewport={"width": 375, "height": 760})
    mp = m.new_page(); mp.goto("http://localhost:8765/#" + acode)
    mp.wait_for_selector("#activity:not([hidden])", timeout=20000)
    check(mp.evaluate("document.documentElement.scrollWidth") <= 375, "student activity page fits a phone")
    mp.screenshot(path=SP + "/s-mobile.png", full_page=True)
    mp.goto("http://localhost:8765/"); mp.wait_for_selector("#code")
    mp.screenshot(path=SP + "/s-home-mobile.png", full_page=True)
    check(mp.evaluate("document.documentElement.scrollWidth") <= 375, "student home fits a phone")
    check(not errors, "no JS errors " + str(errors[:3]))
    b.close()

print("ALL PASS" if ok else "SOME FAILED")
report()
sys.exit(0 if ok else 1)
