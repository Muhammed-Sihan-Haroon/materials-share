# Materials Share — GitHub Pages edition

[![CI](https://github.com/muhammed-sihan-haroon/materials-share/actions/workflows/ci.yml/badge.svg)](https://github.com/muhammed-sihan-haroon/materials-share/actions/workflows/ci.yml)

Share class materials with an 8-character code (e.g. `V2WV-AF63`), collect student work for activities, and return feedback — hosted free on GitHub Pages (optionally on your own domain) plus a free Cloudflare Worker for uploads.

Students use **one code box** on the home page for everything: a materials code, an activity code (to hand in), or their receipt code (to read feedback).

## Architecture

Materials Share has no server of its own to look after. A **static site on GitHub Pages** does all the encryption in the browser, a **small Cloudflare Worker** accepts uploads and hands out keys at the right time, and **GitHub Actions** tests every change.

### System overview

```mermaid
flowchart TB
  subgraph People["Browsers"]
    S["Student<br/>index.html"]
    L["Lecturer<br/>dashboard · modules · marking · quick share"]
  end

  subgraph GH["GitHub"]
    R[("Repository: main<br/>code + encrypted content<br/>s/ a/ m/ keys/")]
    P["GitHub Pages<br/>static hosting"]
    API["GitHub API"]
    ACT["GitHub Actions<br/>CI · nightly cleanup"]
  end

  subgraph CF["Cloudflare"]
    W["Worker: materials-api"]
    KV[("Workers KV<br/>submissions · drafts<br/>feedback · release keys")]
    AI["Workers AI<br/>feedback drafts"]
  end

  S -- "site + encrypted files" --> P
  L -- "site" --> P
  L -- "commit encrypted content<br/>(fine-grained token)" --> API
  API --> R
  R -- "publish" --> P
  R -- "push / PR" --> ACT

  S -- "hand in, read feedback,<br/>fetch released keys" --> W
  L -- "/admin/* with token" --> W
  W -- "is this token's owner<br/>a repo writer?" --> API
  W -- "is the activity open?" --> P
  W <--> KV
  W -- "text of a submission,<br/>only when the lecturer asks" --> AI
```

### What is encrypted, and who can read it

Everything sensitive is encrypted **in the browser** before it leaves the device. GitHub and Cloudflare only ever store ciphertext.

```mermaid
flowchart TB
  PP["Marking passphrase"] -- "PBKDF2 · 600k" --> VK["Vault key (AES-256)"]
  VK -- "wraps" --> PRIV["Lecturer private key<br/>keys/lecturer.json"]
  VK -- "encrypts" --> IDX["Lecturer data: activities, modules,<br/>quick shares · keys/index.bin"]
  VK -- "encrypts" --> DR["Feedback drafts (KV)"]
  VK -- "encrypts" --> TOK["GitHub token<br/>(this device only)"]

  CODE["Share / activity / module code"] -- "PBKDF2 · 400k" --> CK["Folder id + AES key"]
  CK -- "encrypts" --> PUB["Shared files · activity briefs<br/>module index (s/ a/ m/)"]

  IK["Item key (random, per module item)"] -- "encrypts" --> MF["Module files m/…/f/"]
  IK -. "scheduled items: held by the Worker<br/>until the release time" .-> KV2[("KV k:…")]

  PUBK["Lecturer public key"] -- "ECDH P-256 + AES-GCM" --> SUB["Student submissions (KV)"]
  PRIV -. "opens" .-> SUB

  RC["Student receipt code"] -- "PBKDF2 · 400k" --> RK["Feedback key"]
  RK -- "encrypts" --> FB["Released feedback (KV)"]
```

| Data | Stored in | Encrypted with | Readable by |
|---|---|---|---|
| Shared files, activity briefs, module index | GitHub repo (`s/`, `a/`, `m/`) | Key derived from the code | Anyone with the code |
| Module files | GitHub repo (`m/…/f/`) | Random item key | Module code holders, once published or released |
| Student submissions | Cloudflare KV | Lecturer's public key | Lecturer (marking passphrase) |
| Feedback drafts | Cloudflare KV | Vault key | Lecturer |
| Released feedback | Cloudflare KV | Key derived from the receipt code | The student with the receipt |
| Lecturer's private key and data | GitHub repo (`keys/`) | Vault key | Lecturer |
| GitHub token | Lecturer's browser | Vault key | Lecturer, on that device |
| Quiz questions | GitHub repo (`a/`) | Key derived from the activity code | Anyone with the code (no answers included) |
| Quiz answer keys | Cloudflare KV (`q:…`) | Not encrypted: the service needs them to mark | The submissions service only |

### A student hands in work and gets feedback

```mermaid
sequenceDiagram
  autonumber
  actor St as Student
  participant Pg as GitHub Pages
  participant Wk as Worker
  participant KV as Workers KV
  actor Le as Lecturer
  participant AI as Workers AI

  St->>Pg: Enter activity code
  Pg-->>St: Encrypted brief + worksheet
  Note over St: Decrypt brief with the code.<br/>Seal work with the lecturer's public key.<br/>Generate a private receipt code.
  St->>Wk: POST /submit (sealed package)
  Wk->>Pg: Activity open? (meta.json)
  Wk->>KV: store s:activity:receipt
  Wk-->>St: 201 Handed in, shows receipt code

  Le->>Wk: GET /admin/list, /admin/sub (token)
  Wk-->>Le: Sealed submissions
  Note over Le: Unlock with passphrase, preview files
  opt AI draft
    Le->>Wk: POST /admin/ai (extracted text, criteria, model answer)
    Wk->>AI: Draft criteria, mark and comments
    AI-->>Wk: JSON draft
    Wk-->>Le: Draft to check and edit
  end
  Le->>Wk: PUT /admin/feedback (sealed with receipt key)
  St->>Wk: GET /feedback/receipt-id
  Wk-->>St: Encrypted feedback, opened with the receipt code
```

### Answers that unlock on time

```mermaid
sequenceDiagram
  actor Le as Lecturer
  participant Rp as GitHub repo / Pages
  participant Wk as Worker + KV
  actor St as Student

  Le->>Rp: Commit answers file (encrypted with a new item key)<br/>module index lists it as "Opens Fri 17:00", no key
  Le->>Wk: PUT /admin/key (item key, release time)
  St->>Wk: GET /key/item (before Friday 17:00)
  Wk-->>St: 423 Not yet, "Opens Fri 17:00"
  St->>Wk: GET /key/item (after the release time)
  Wk-->>St: Item key
  St->>Rp: Download encrypted answers
  Note over St: Decrypt in the browser
```

### CI pipeline

```mermaid
flowchart LR
  DEV["Push to main / pull request"] --> F{"Only data changed?<br/>s/ a/ m/ keys/"}
  F -- yes --> SKIP["Skip CI"]
  F -- no --> SC["Static checks<br/>scripts parse · no CDN scripts<br/>script policy on every page"]
  SC --> E2E["End-to-end tests<br/>clean copy of the site · real worker.js<br/>in-memory KV · stand-in AI · mocked GitHub API<br/>headless Chromium"]
  E2E --> OUT["Run summary: pass/fail table<br/>screenshots artifact"]
  DB["Dependabot<br/>monthly, grouped"] --> PR["Update PR"] --> SC
  E2E -- "green" --> GATE["Ruleset: checks required<br/>before merging to main"]
```

### Repository layout

```text
index.html          student page: one box for module, materials, activity and receipt codes
dashboard.html      lecturer home: needs attention, coming up, module cards
modules.html        module file manager: weeks, drafts, publish, schedule
review.html         activities and marking, AI drafts
admin.html          quick share
lecturer.js         lecturer sign-in, session, shared helpers
shared.js           crypto and data formats used by every page
gh.js               GitHub API helpers (commits)
config.js           site name, salt, submissions service address
style.css           design system
worker.js           Cloudflare Worker: submissions, feedback, release keys, AI drafts
vendor/             self-hosted JSZip, Mammoth (Word), PDF.js
s/  a/  m/  keys/   published content, all encrypted (written by the site)
tests/              static checks, end-to-end suite, local worker runner
.github/            CI, nightly cleanup, Dependabot
```

## How it works

- **You** open `admin.html`, pick files, and press *Encrypt, upload & create code*. Your browser encrypts everything (AES-256-GCM) with a key derived from a fresh random code, then commits the encrypted files to this repo. A presenter screen shows the address and code for the projector.
- **Students** open the site, type the code (or follow `site/#CODE`). Their browser derives the same key, fetches the encrypted files and decrypts them locally. Single files or "Download all" as a zip.
- **The repo only ever contains ciphertext.** Titles, file names and contents are all encrypted; folder names are derived from the code via PBKDF2 (400,000 rounds), so they reveal nothing.
- **Expiry**: the student page refuses expired shares, and a daily GitHub Action deletes expired folders.

## Set up (about 10 minutes)

1. **Create a repository** on GitHub, e.g. `materials`.
   - Free account → must be **public** (the files in it are encrypted, so that's fine).
   - GitHub Pro / Team → can be private.
2. **Upload this folder's contents** to the repo root, including the hidden `.github` folder. Easiest with git:
   ```bash
   cd materials-share-github
   git init -b main && git add -A && git commit -m "Materials Share"
   git remote add origin https://github.com/YOUR-USERNAME/materials.git
   git push -u origin main
   ```
3. **Turn on Pages**: repo → *Settings → Pages* → Source: *Deploy from a branch* → `main` / `(root)` → Save. After a minute your site is at `https://YOUR-USERNAME.github.io/materials/`.
4. **Allow the cleanup job to commit**: *Settings → Actions → General → Workflow permissions* → *Read and write permissions*.
5. **Create an upload token**: GitHub → *Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token*
   - Repository access: *Only select repositories* → this repo
   - Permissions: *Contents → Read and write* (nothing else)
   - Expiry: e.g. 90 days (you'll just paste a new one when it runs out)
6. Open `https://YOUR-USERNAME.github.io/materials/admin.html`, paste the repo name and token, tick *Remember on this device* if it's your own machine, and press **Connect**.

## Your own domain (optional)

1. At your domain's DNS provider add a **CNAME** record: `get` → `YOUR-USERNAME.github.io`
2. Repo → *Settings → Pages → Custom domain* → `get.yourdomain.com` → Save, then tick **Enforce HTTPS** once it's offered (can take up to an hour).

Students then go to `get.yourdomain.com`.

## Day to day

- New share: `admin.html` → files → create. Live within about a minute.
- **Show** re-opens the presenter screen; **Delete** removes the share immediately (GitHub's cache may serve it for up to ~10 minutes).
- The share list lives in the browser you created it from. Codes can't be recovered from the repo — that's what keeps them secret. Use the same browser, or note codes down.

## Limits and honest caveats

- **50 MB per file**; keep the whole repo under ~1 GB (GitHub Pages limit). Delete old shares each semester.
- **No download counts or download caps** — a static site can't count.
- **Code strength**: 8 characters from 31 symbols (~850 billion combinations), each guess costing 400k PBKDF2 rounds. Fine for teaching materials; don't use it for anything confidential (personal data, exam papers).
- **Deleted files remain in git history** (still encrypted). For a clean slate, delete and recreate the repo.
- `config.js` holds your site's salt. **Never change it** after sharing codes, or every existing code stops working.


## Lecturer pages

- **Dashboard** (`dashboard.html`) is your home page: work waiting for feedback, deadlines and scheduled releases in the next two weeks, and a card per module.
- **Modules** (`modules.html`): one student code per module for the whole semester. Each module has weeks; drag files onto a week (or use *Add files*) and they arrive as **drafts** with a guessed type (Material, Worksheet, Answers). Publish, unpublish, schedule, edit, move between weeks, reorder, delete, search.
  - **Scheduled** items (e.g. answers) are listed for students with "Opens …" and unlock by themselves at that time: the item's key is held by the submissions service and handed out only after the release time.
  - **Add activity** links an activity into a week; students open it from the module page. New activities can also be added to a module week when you create them.
- **Activities & marking** (`review.html`) and **Quick share** (`admin.html`, one-off files with their own code) work as before.

### Signing in

- Your **marking passphrase** signs you in on every lecturer page. The GitHub token is stored on your device only in encrypted form, locked by the passphrase, so you no longer paste it each time.
- *Stay signed in* keeps you signed in for 8 hours. The unlocked keys are kept as non-extractable browser keys, which pages can use but no script can copy out. **Sign out** clears them; use it on shared computers.
- All JavaScript libraries are served from this repo (`vendor/`), and lecturer pages refuse scripts from any other site.

## Submissions & feedback

### How it works

- **Activities** (`review.html` → *New activity*): title, instructions, optional deadline and mark, feedback criteria and your own quick comments. You get a code to show in class.
- **Students** enter the activity code, read the brief, upload files (20 MB total) with their name and student number, and get a **receipt code**.
- **You** open the activity, click a submission to preview it (PDF, Word, images, code, notebooks, zip listings), tick *Met / Partly met / Not yet* per criterion, add a mark and comments (click quick comments to insert them), then **Save draft** or **Save & release**. *Release all drafts* and *Export CSV* work per activity.
- **Students** enter their receipt code to read released feedback. *Withdraw* hides it again.

### Quizzes (multiple choice and fill in the blank)

- **New activity → Quiz**, then choose a **Word, PDF or text file** with your questions. The page reads it and shows each question with its answers ticked, so you can check them before publishing. You can also edit the text in the box.
- Writing the file: number each question (`1.`), letter the options (`a)`), and mark the right one with `*` at the end, by making it **bold**, or with an `Answer: b` line. Fill in the blank: `RAM is [[volatile|temporary]] memory.` Short answer: a question with an `Answer:` line. `(2 marks)` sets the marks. [Download the Word template](templates/Quiz_Template.docx).
- The answer key is kept by the submissions service, not in the published quiz, so students can't find it in the page. Each attempt is marked there. Capitals, spaces and a final full stop don't matter; numbers can have a range (`3.14 ± 0.01`).
- Choose whether students see their score **straight away** or **when you release it**, and whether they see the correct answers.
- In **Activities & marking** you see each score, every answer, near-misses flagged as "Close: check", and a **Count as correct** tick to accept an answer. **Release all scores** releases everyone's latest attempt. **Question breakdown** shows how many got each question right and the most common wrong answer.
- **Student details:** hand-ins and quizzes require a real name and a student number. The format follows the activity's module code: **QH…** modules (QA) need a number starting with **20** (e.g. 20123456), **COM…** modules (Ulster) need **B00** + 6 digits (e.g. B00123456), and any other module, or none, accepts either. To use one pattern everywhere, add `studentIdPattern: "^…$"` to `config.js`, and a `STUDENT_ID_PATTERN` variable on the worker for live games.
- **Integrity alerts** (quizzes and live games): copying a question, pasting into an answer, right-clicking a question or leaving the page (another tab or app) shows the student a warning and is recorded against that question. You see a ⚑ count in the submissions table, the details per question when you open an attempt, a column in the question breakdown and the CSV; in a live game a private ⚑ button on the host screen lists who, which question and what. Students are told up front. These are signals, not proof: a second device or a photo of the screen can't be detected.
- Quizzes are for formative checks: students can retake them (the latest attempt counts) and nothing stops them looking things up.
- Quizzes need the updated `worker.js` deployed to Cloudflare.

### Live quizzes (Kahoot-style)

- **Live quiz** in the lecturer menu: choose one of your quiz activities (or upload a quiz file in the same format), pick the time per question, and **Open the game**. The projector shows the address, `…/play.html`, and a 6-digit game PIN.
- Students join on their phones with the PIN, their **real name** and their **student number** (format set by the module code you enter when opening the game: 20… for QH modules, B00… for COM modules; they can also type the PIN into the usual code box). One place per student number; a student who closes the page can rejoin with the same name and number and keeps their score. Only names appear on the projector. Click a name in the lobby to remove it.
- Each question shows on the projector with a countdown. It closes when time runs out or everyone has answered, then shows how many chose each option. Correct answers score 500–1,000 points, more for answering faster. After each question the answer chart and the leaderboard (with points gained that round) show together. The game ends with a podium and every student's points per question. **Download results (CSV)** includes names, student numbers, scores and integrity alerts with times.
- Keyboard: Space, Enter or → moves the game on, so you can use a presenter clicker.
- Needs a free **Cloudflare D1** database bound to the worker as `DB` (Storage & databases → D1 → Create; worker → Settings → Bindings → Add → D1 database, variable name `DB`). The tables are created automatically. Games and nicknames are deleted after a day.
- Free plan limits: phones check for updates every 1–2 seconds, so a 15-minute game with 40 students uses about 25,000 of the 100,000 worker requests available each day.

### Activity tools

- **Change deadline**: new date and time, no deadline, or late work on/off.
- **Module**: put an activity into a module week, move it to another module or week, or take it out of the module. Its code, submissions and feedback stay the same.
- **Answers**: add or replace the private model answer (only you and the AI checker see it), and add answer files for students. Share them now, from a release time (the key is held by the submissions service until then), or not yet. Students open them on the activity page.

### Worksheets, model answers and AI drafts

- When you create an activity you can attach **worksheet files** (students download them from the activity page) and a **model answer or marking notes** (typed, or a Word/PDF/text file). The model answer is only ever seen by you and the AI checker.
- **AI draft all new** (or **Draft with AI** on one submission) reads each submission in your browser — Word, PDF, PowerPoint, Excel, notebooks, code, zips of code — and asks Cloudflare Workers AI to draft criteria judgements, a mark and formative comments against your criteria and model answer.
- Drafts are marked **AI draft** with the AI's one-line reason under each criterion (only you see the reasons). **Nothing reaches students until you release it.** Editing and saving a draft marks it as reviewed; *Release all drafts* warns you if any AI drafts haven't been edited.
- Images and scanned PDFs can't be read by the checker — look at those yourself.
- Free allowance: Workers AI includes 10,000 "neurons" a day, enough for roughly 50 drafts; it resets at 00:00 UTC. Set an `AI_MODEL` variable on the worker to try another model.
- **Using OpenAI (GPT) instead:** add a secret called `OPENAI_API_KEY` to the worker (Settings → Variables and secrets → Add → type *Secret*). When it is set, drafts use OpenAI instead of Workers AI. The default model is `gpt-5.4-mini`; add a text variable `OPENAI_MODEL` to choose another. Delete the secret to go back to Workers AI. Submission text is then sent to OpenAI's API, so check this fits your institution's data policy.
- Student work is sent as text to Workers AI only when you click an AI button; the student submit page tells students an AI tool may help draft feedback.

### Labs (interactive practicals)

Browser-based practicals live in the site under `lab/<name>/` and are listed in `labs.js`. The first is the **Foundry Hub Networking Lab** (`lab/networking/`: network simulation, Red vs Blue live and projector modes, and a lecturer console).

- **Labs** in the lecturer menu lists each lab with a link to every mode and to its lecturer console.
- On the **Modules** page, **Add lab** in a week puts the lab in that week, opening in the mode you choose. Students see **Open lab** when they enter the module code, and it opens in a new tab. Draft, published and scheduled work as for any other item, and the link is stored encrypted like the rest of the module.
- On a device where you've signed in as lecturer, the lab's own Lecturer Console opens without its key.
- The lab pages are public files like the rest of the site, and the lab's answers are in its page code (see `lab/networking/README.md`).

### Checking written work: AI use, citations and references

Open a submission and click **Check AI use & references**. It reads the files in your browser (Word, PDF, PowerPoint, text) and shows:

- **Signs of AI tools.** *Strong* signs are text a chatbot leaves behind: links ending `utm_source=chatgpt.com`, ChatGPT citation markers, "Certainly! Here is…", "As an AI language model", unfilled `[Insert …]` placeholders, pasted Markdown. *Weak* signs are style hints: words chatbots overuse (delve, pivotal, multifaceted…), very even sentence lengths, lots of long dashes. If AI drafts are switched on, an **AI reader** also points to specific passages and suggests questions to ask the student.
- **Citations and references.** Finds in-text citations (Harvard/APA author-date and IEEE numbered) and the reference list, then lists citations with no reference, references never cited, mixed styles, duplicates, missing years and web sources with no date accessed.
- **Reference lookups.** Each reference (up to 40) is looked up on [Crossref](https://www.crossref.org/): a DOI that doesn't exist, or that belongs to a different paper, is flagged in red. Books are often not on Crossref, so "not found" means check by hand, not "fake".
- **Websites.** Website references are opened: the page's title is compared with the title the student gives, dead links are flagged (with an archived copy from the Wayback Machine when there is one), and links that only go to a home page are noted. Also flagged: no date accessed, access dates before publication or after hand-in, no author or organisation, citations like (BBC, n.d.) and (NCSC, 2023) matched to "National Cyber Security Centre", web addresses pasted into the text instead of cited, and sources worth a second look (essay or answer-sharing sites such as Chegg or Course Hero, AI tools, Wikipedia, blogs, forums, videos, tutorial sites). Some sites block automated checks; those say "open it yourself".

**Check all for AI & references** (above the submissions list) runs the same checks on every submission, including ones handed in before this feature existed. Each row gets small flags: **AI ⚠** (strong signs), **refs ×** (references not found), **style** (weak signs and AI reader notes), **cite** (citation and reference issues), or **checks clear**. Open a student to see the details. Results stay while the page is open, and **Export CSV** adds them as extra columns. Before it starts, it asks whether to include the AI reader, which takes about 20 seconds per student and uses your AI allowance.

**Copy report** gives a plain-text summary for your notes. Nothing is saved or shown to the student. These are pointers for a conversation, not proof: AI-writing detection is unreliable, so never use it on its own as evidence in a misconduct case. Only reference titles and DOIs go to Crossref; the full text goes only to your AI provider, as with AI drafts.

### Privacy

- Submissions are encrypted in the student's browser with your **public key**; only your **marking passphrase** can open them. The passphrase-protected private key lives in `keys/lecturer.json` in the repo. **If you forget the passphrase, submissions can't be recovered.**
- Feedback is encrypted with the student's receipt code. Drafts are encrypted with your passphrase.
- Cloudflare stores only ciphertext. The submissions service accepts lecturer requests only with a GitHub token whose owner can push to your repo.
- Use this for formative activities. Assessed coursework still belongs in Blackboard/Turnitin.
- Students identify themselves by typing name and student number; there is no student login.

### One-time setup (about 15 minutes)

**A. Create the Cloudflare service**

1. Sign up free at dash.cloudflare.com.
2. **Storage & databases → KV → Create namespace**, name it `materials-share`.
3. **Workers & Pages → Create → Create Worker**, name it `materials-share`, **Deploy**, then **Edit code**. Replace everything with the contents of `worker.js` and **Deploy**.
4. Worker → **Settings → Bindings → Add → KV namespace**: variable name `KV`, namespace `materials-share`. For AI drafts also **Add → Workers AI**, variable name `AI`.
5. Worker → **Settings → Variables and secrets → Add** (type *Text*):
   - `REPO` = `your-username/your-repo` (e.g. `muhammed-sihan-haroon/materials-share`)
   - `SITE_URL` = your site address without a trailing slash (e.g. `https://muhammed-sihan-haroon.github.io/materials-share`)
   Then **Deploy**.
6. Open the worker's `…workers.dev` address; it should say *Materials Share submissions service is running.*

**B. Point the site at it**

7. In the repo edit `config.js` and set `submitUrl: "https://materials-share.YOUR-SUBDOMAIN.workers.dev"`. Don't touch `salt`.
8. Upload the new/changed files: `index.html`, `review.html`, `admin.html`, `shared.js`, `gh.js`, `style.css` (and this README). `worker.js` doesn't need to be in the repo.

**C. First use**

9. Open `review.html`, connect with your token, create your marking passphrase.
10. Create a test activity, wait a minute, submit something from your phone, then review and release feedback.

### Limits

- Cloudflare free plan: 1,000 uploads/feedback saves per day, 1 GB storage, 20 MB per submission — comfortably enough for a few classes. Delete old submissions each semester (*Close submissions* stops new ones).
- New activities and *Close/Reopen* take about a minute to apply (GitHub Pages publishing).
- Anyone with an activity code can submit; check the name and student number you see.

## Development and CI

Every push to `main` and every pull request runs [`.github/workflows/ci.yml`](.github/workflows/ci.yml):

1. **Static checks** (`tests/check-syntax.mjs`): every JavaScript file and inline script parses, pages only load scripts from this site, and every page sets a script policy.
2. **End-to-end tests** (`tests/e2e.py`): serves a clean copy of the site (never your live `s/`, `a/`, `m/` or `keys/` data), runs the real `worker.js` under Node with an in-memory KV and a stand-in AI model, simulates GitHub's API, and drives lecturer and student flows in headless Chromium. Screenshots are kept as a build artifact for 7 days.

Commits that only change published data (shares, activities, modules) skip CI. Dependabot proposes monthly updates for the CI tools.

Run locally:

```bash
pip install -r tests/requirements.txt
python -m playwright install chromium
node tests/check-syntax.mjs
python tests/e2e.py
```