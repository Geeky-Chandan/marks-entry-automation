"""Behavioural tests for the mock examination portal (v1 flow + chaos mode).

Runs in-process with FastAPI's TestClient against a throwaway database:

    python mock-portal/test_mock_portal.py

Set PORTAL_TEST_DIR to keep the database somewhere specific; otherwise a
temporary directory is used. Prints one PASS/FAIL line per check and exits
non-zero if any check failed.
"""
import os
import sqlite3
import sys
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional

TEST_DIR = Path(os.getenv("PORTAL_TEST_DIR") or tempfile.mkdtemp(prefix="mock-portal-test-"))
TEST_DIR.mkdir(parents=True, exist_ok=True)
DB_FILE = TEST_DIR / "portal-test.db"
if DB_FILE.exists():
    DB_FILE.unlink()
os.environ["PORTAL_DB"] = str(DB_FILE)
os.environ.pop("PORTAL_CHAOS", None)
os.environ.pop("PORTAL_SYNC_TOKEN", None)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app as portal  # noqa: E402  (env must be set before import)
from fastapi.testclient import TestClient  # noqa: E402

TOKEN = {"X-Sync-Token": "mock-portal-sync"}
FAILURES: List[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + label + (f"  [{detail}]" if detail and not condition else ""),
          flush=True)
    if not condition:
        FAILURES.append(label)


# ---------------------------------------------------------------------------
# A tiny DOM so assertions read like selectors.
# ---------------------------------------------------------------------------
class Node:
    def __init__(self, tag: str, attrs: Dict[str, str], parent: Optional["Node"]):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: List["Node"] = []
        self.parts: List[str] = []

    @property
    def text(self) -> str:
        chunks = list(self.parts)
        for child in self.children:
            chunks.append(child.text)
        return " ".join(" ".join(chunks).split())

    def iter(self):
        yield self
        for child in self.children:
            yield from child.iter()

    def find_all(self, tag: Optional[str] = None, **attrs) -> List["Node"]:
        found = []
        for node in self.iter():
            if tag and node.tag != tag:
                continue
            # Keyword names use _ for - (data_enrollment -> data-enrollment);
            # True means "attribute present".
            if all((node.attrs.get(k.replace("_", "-")) == v) if v is not True
                   else k.replace("_", "-") in node.attrs for k, v in attrs.items()):
                found.append(node)
        return found

    def find(self, tag: Optional[str] = None, **attrs) -> Optional["Node"]:
        found = self.find_all(tag, **attrs)
        return found[0] if found else None

    def has_class(self, name: str) -> bool:
        return name in self.attrs.get("class", "").split()

    def by_class(self, name: str, tag: Optional[str] = None) -> List["Node"]:
        return [n for n in self.iter() if n.has_class(name) and (tag is None or n.tag == tag)]


class _Builder(HTMLParser):
    VOID = {"input", "br", "img", "meta", "link", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.current = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.current)
        self.current.children.append(node)
        if tag not in self.VOID:
            self.current = node

    def handle_endtag(self, tag):
        node = self.current
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self.current = node.parent

    def handle_data(self, data):
        self.current.parts.append(data)


def dom(html: str) -> Node:
    builder = _Builder()
    builder.feed(html)
    return builder.root


def by_id(doc: Node, element_id: str) -> Optional[Node]:
    return doc.find(id=element_id)


def button(doc: Node, value: str) -> Optional[Node]:
    return next((n for n in doc.find_all("input", type="submit") if n.attrs.get("value") == value), None)


def entry_rows(doc: Node) -> Dict[str, Node]:
    """{enrollment: <input>} for the entry grid, found by the visible enrollment
    cell (works with and without dynamic ids)."""
    rows = {}
    table = doc.by_class("grid", "table")[0]
    for tr in table.find_all("tr"):
        cells = tr.find_all("td")
        field = tr.find("input", type="text")
        if len(cells) >= 2 and field is not None:
            rows[cells[1].text] = field
    return rows


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
def make_sheet(client: TestClient, code: str, count: int, max_marks: int = 40) -> List[str]:
    enrollments = [f"9{code.replace('-', '')[:4].upper():>4}{i:05d}" for i in range(1, count + 1)]
    payload = {
        "students": [{"enrollment_no": e, "name": f"Candidate {e[-3:]}"} for e in enrollments],
        "sheets": [{"code": code, "course": "TST101", "title": "Test Subject",
                    "exam": "Internal Assessment 1", "max_marks": max_marks,
                    "enrollments": enrollments}],
    }
    response = client.post("/__dev/sync", json=payload, headers=TOKEN)
    assert response.status_code == 200, response.text
    return enrollments


def chaos(client: TestClient, **patch):
    response = client.post("/__dev/chaos", json=patch, headers=TOKEN)
    assert response.status_code == 200, response.text
    return response.json()


def reset(client: TestClient) -> None:
    client.post("/__dev/chaos/reset", headers=TOKEN)
    client.post("/__dev/stats/reset", headers=TOKEN)


def stats(client: TestClient) -> Dict[str, int]:
    return client.get("/__dev/stats", headers=TOKEN).json()


def login(client: TestClient) -> None:
    response = client.post("/login", data={"username": "examcell", "password": "portal123"},
                           follow_redirects=False)
    assert response.status_code == 303, response.status_code


def drafts_in_db(code: str) -> int:
    with sqlite3.connect(DB_FILE) as conn:
        return conn.execute("SELECT COUNT(*) FROM portal_drafts WHERE sheet_code = ?",
                            (code,)).fetchone()[0]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_token_guard(client: TestClient) -> None:
    check("dev: GET /__dev/chaos without token -> 401", client.get("/__dev/chaos").status_code == 401)
    check("dev: GET /__dev/chaos wrong token -> 403",
          client.get("/__dev/chaos", headers={"X-Sync-Token": "nope"}).status_code == 403)
    check("dev: POST /__dev/chaos without token -> 401",
          client.post("/__dev/chaos", json={"page_size": 2}).status_code == 401)
    check("dev: GET /__dev/stats wrong token -> 403",
          client.get("/__dev/stats", headers={"X-Sync-Token": "nope"}).status_code == 403)
    check("dev: POST /__dev/sync wrong token -> 403",
          client.post("/__dev/sync", json={}, headers={"X-Sync-Token": "x"}).status_code == 403)
    check("dev: GET /__dev/chaos with token -> 200 defaults",
          client.get("/__dev/chaos", headers=TOKEN).json() == portal.CHAOS_DEFAULTS)
    bad = client.post("/__dev/chaos", json={"error_rate": 2}, headers=TOKEN)
    check("dev: out-of-range error_rate rejected with 400", bad.status_code == 400)
    bad = client.post("/__dev/chaos", json={"page_sise": 2}, headers=TOKEN)
    check("dev: unknown chaos field rejected with 400", bad.status_code == 400)


def test_v1_flow(client: TestClient) -> None:
    reset(client)
    code = "TV1-IA1"
    enrollments = make_sheet(client, code, 5)

    failed = client.post("/login", data={"username": "examcell", "password": "wrong"})
    page = dom(failed.text)
    check("v1: bad credentials -> 401 with .portal-error",
          failed.status_code == 401 and bool(page.by_class("portal-error")))

    login_page = dom(client.get("/login").text)
    check("v1: login page has #username #password #btn-login",
          all(by_id(login_page, i) is not None for i in ("username", "password", "btn-login")))
    login(client)
    courses = dom(client.get("/courses").text)
    check("v1: #session-user after sign-in", by_id(courses, "session-user") is not None)

    response = client.get(f"/entry/{code}")
    page = dom(response.text)
    rows = page.find_all("tr", data_enrollment=True)
    form = page.find("form")
    check("v1: entry page has #marks-table and one tr[data-enrollment] per candidate",
          by_id(page, "marks-table") is not None and len(rows) == 5)
    check("v1: inputs named marks_<enrollment> with matching ids",
          all(page.find("input", name=f"marks_{e}", id=f"marks_{e}") for e in enrollments))
    check("v1: single page has #btn-preview, no #btn-save-next, no #page-indicator",
          by_id(page, "btn-preview") is not None and by_id(page, "btn-save-next") is None
          and by_id(page, "page-indicator") is None)
    check("v1: form posts to /entry/{code}/preview", form.attrs.get("action") == f"/entry/{code}/preview")
    check("v1: no csrf_token field by default", page.find("input", name="csrf_token") is None)

    invalid = client.post(f"/entry/{code}/preview", data={f"marks_{enrollments[0]}": "55"})
    page = dom(invalid.text)
    check("v1: out-of-range mark -> 400 entry page with #portal-validation-error",
          invalid.status_code == 400 and by_id(page, "portal-validation-error") is not None
          and by_id(page, "marks-table") is not None)
    check("v1: rejected value is kept in the input",
          page.find("input", name=f"marks_{enrollments[0]}").attrs.get("value") == "55")

    empty = client.post(f"/entry/{code}/preview", data={})
    check("v1: preview with nothing entered -> 400 'No marks were entered'",
          empty.status_code == 400 and "No marks were entered" in empty.text)

    marks = {enrollments[0]: "12", enrollments[1]: "ab", enrollments[2]: "",
             enrollments[3]: "7.50", enrollments[4]: "40"}
    confirm = client.post(f"/entry/{code}/preview", data={f"marks_{e}": v for e, v in marks.items()})
    page = dom(confirm.text)
    shown = {tr.attrs["data-enrollment"]: tr.find_all("td")[3].text
             for tr in by_id(page, "confirm-table").find_all("tr", data_enrollment=True)}
    expected = {enrollments[0]: "12", enrollments[1]: "AB", enrollments[3]: "7.5",
                enrollments[4]: "40"}
    check("v1: confirm page lists the posted non-blank marks, normalised", shown == expected, str(shown))
    check("v1: confirm page has #btn-final-submit", by_id(page, "btn-final-submit") is not None)

    confirm_fields = {n.attrs["name"]: n.attrs["value"]
                      for n in page.find_all("input", type="hidden")}
    done = client.post(f"/entry/{code}/submit", data=confirm_fields)
    page = dom(done.text)
    reference = by_id(page, "reference-number")
    check("v1: final submit shows #submission-success and a REF- number",
          by_id(page, "submission-success") is not None and reference is not None
          and reference.text.startswith("REF-"))

    page = dom(client.get(f"/records/{code}").text)
    recorded = {tr.attrs["data-enrollment"]: tr.by_class("marks", "td")[0].text
                for tr in by_id(page, "records-table").find_all("tr", data_enrollment=True)}
    check("v1: records page rows carry td.marks with the committed values", recorded == expected,
          str(recorded))
    check("v1: drafts cleared after submit", drafts_in_db(code) == 0)

    page = dom(client.get(f"/entry/{code}").text)
    check("v1: entry inputs show recorded marks after submit",
          page.find("input", name=f"marks_{enrollments[0]}").attrs.get("value") == "12")
    check("v1: unauthenticated entry request redirects to /login",
          TestClient(portal.app).get(f"/entry/{code}", follow_redirects=False).headers.get("location")
          == "/login")


def test_pagination(client: TestClient) -> None:
    reset(client)
    code = "TPG-IA1"
    enrollments = make_sheet(client, code, 7)
    chaos(client, page_size=3)
    login(client)

    page = dom(client.get(f"/entry/{code}").text)
    nxt = by_id(page, "btn-save-next")
    check("paging: page 1 shows 'Page 1 of 3' and 3 rows",
          by_id(page, "page-indicator").text == "Page 1 of 3"
          and len(page.find_all("tr", data_enrollment=True)) == 3)
    check("paging: #btn-save-next posts to /save?page=1 via formaction",
          nxt is not None and nxt.attrs.get("formaction") == f"/entry/{code}/save?page=1"
          and nxt.attrs.get("value") == "Save & Next")
    check("paging: #btn-preview on page 1", by_id(page, "btn-preview") is not None)

    saved = client.post(f"/entry/{code}/save?page=1",
                        data={f"marks_{e}": v for e, v in zip(enrollments[:3], ["10", "AB", "20"])},
                        follow_redirects=False)
    check("paging: save redirects (303) to page 2",
          saved.status_code == 303 and saved.headers["location"] == f"/entry/{code}?page=2")

    page = dom(client.get(f"/entry/{code}?page=2").text)
    rows = [tr.attrs["data-enrollment"] for tr in page.find_all("tr", data_enrollment=True)]
    check("paging: page 2 shows the next 3 candidates and 'Page 2 of 3'",
          rows == enrollments[3:6] and by_id(page, "page-indicator").text == "Page 2 of 3")

    invalid = client.post(f"/entry/{code}/save?page=2", data={f"marks_{enrollments[3]}": "abc"},
                          follow_redirects=False)
    page = dom(invalid.text)
    check("paging: invalid value on save -> 400 re-render of page 2 with #portal-validation-error",
          invalid.status_code == 400 and by_id(page, "portal-validation-error") is not None
          and by_id(page, "page-indicator").text == "Page 2 of 3")
    check("paging: rejected save stored no drafts for page 2", drafts_in_db(code) == 3)

    client.post(f"/entry/{code}/save?page=2",
                data={f"marks_{e}": v for e, v in zip(enrollments[3:6], ["30", "", "15"])},
                follow_redirects=False)

    page = dom(client.get(f"/entry/{code}?page=1").text)
    first = page.find("tr", data_enrollment=enrollments[0])
    check("paging: revisiting page 1 shows its drafts",
          first.find("input").attrs.get("value") == "10"
          and "Draft saved" in first.by_class("row-status")[0].text)

    page = dom(client.get(f"/entry/{code}?page=3").text)
    check("paging: last page has no #btn-save-next but has #btn-preview",
          by_id(page, "btn-save-next") is None and by_id(page, "btn-preview") is not None)
    check("paging: last page form posts preview with ?page=3",
          page.find("form").attrs.get("action") == f"/entry/{code}/preview?page=3")
    check("paging: out-of-range page is clamped",
          "Page 3 of 3" in client.get(f"/entry/{code}?page=99").text)

    confirm = client.post(f"/entry/{code}/preview?page=3", data={f"marks_{enrollments[6]}": "5"})
    page = dom(confirm.text)
    shown = {tr.attrs["data-enrollment"]: tr.find_all("td")[3].text
             for tr in by_id(page, "confirm-table").find_all("tr", data_enrollment=True)}
    expected = {enrollments[0]: "10", enrollments[1]: "AB", enrollments[2]: "20",
                enrollments[3]: "30", enrollments[5]: "15", enrollments[6]: "5"}
    check("paging: preview confirms drafts from every page", shown == expected, str(shown))

    counters = stats(client)
    check("paging: stats count 2 saves and 1 preview",
          counters["saves"] == 2 and counters["previews"] == 1, str(counters))

    confirm_fields = {n.attrs["name"]: n.attrs["value"] for n in page.find_all("input", type="hidden")}
    done = dom(client.post(f"/entry/{code}/submit", data=confirm_fields).text)
    check("paging: submit succeeds", by_id(done, "submission-success") is not None)
    check("paging: submit clears the sheet's drafts", drafts_in_db(code) == 0)
    page = dom(client.get(f"/records/{code}").text)
    recorded = {tr.attrs["data-enrollment"]: tr.by_class("marks", "td")[0].text
                for tr in page.find_all("tr", data_enrollment=True)}
    check("paging: records hold every page's marks", recorded == expected, str(recorded))
    page = dom(client.get(f"/entry/{code}?page=1").text)
    first = page.find("tr", data_enrollment=enrollments[0])
    check("paging: after submit inputs show recorded marks ('On record')",
          first.find("input").attrs.get("value") == "10"
          and "On record" in first.by_class("row-status")[0].text)
    check("paging: submit counted", stats(client)["submits"] == 1)


def test_error_rate(client: TestClient) -> None:
    reset(client)
    code = "TER-IA1"
    enrollments = make_sheet(client, code, 2)
    login(client)
    chaos(client, error_rate=1.0)

    response = client.get(f"/entry/{code}")
    page = dom(response.text)
    marker = by_id(page, "portal-server-error")
    check("errors: GET entry -> 503 with #portal-server-error",
          response.status_code == 503 and marker is not None
          and marker.text == "Service Temporarily Unavailable")
    check("errors: POST save -> 503",
          client.post(f"/entry/{code}/save", data={}, follow_redirects=False).status_code == 503)
    check("errors: POST preview -> 503",
          client.post(f"/entry/{code}/preview",
                      data={f"marks_{enrollments[0]}": "3"}).status_code == 503)
    check("errors: courses and records are never failed",
          client.get("/courses").status_code == 200 and client.get(f"/records/{code}").status_code == 200)
    check("errors: stats count 3 injected errors", stats(client)["errors_injected"] == 3)
    check("errors: injected failure stored no drafts", drafts_in_db(code) == 0)


def test_seed_reproducible(client: TestClient) -> None:
    reset(client)
    code = "TSD-IA1"
    make_sheet(client, code, 2)
    login(client)

    def sequence() -> List[int]:
        chaos(client, error_rate=0.5, seed=1234)
        return [client.get(f"/entry/{code}").status_code for _ in range(30)]

    first, second = sequence(), sequence()
    check("seed: same seed gives the same failure sequence", first == second)
    check("seed: sequence mixes 200 and 503", {200, 503} == set(first), str(set(first)))
    chaos(client, seed=99)
    third = [client.get(f"/entry/{code}").status_code for _ in range(30)]
    check("seed: a different seed gives a different sequence", third != first)


def test_session_ttl(client: TestClient) -> None:
    reset(client)
    code = "TTL-IA1"
    make_sheet(client, code, 2)
    chaos(client, session_ttl_requests=3)
    login(client)
    statuses = [client.get(path, follow_redirects=False).status_code
                for path in ("/courses", f"/entry/{code}", f"/entry/{code}")]
    check("ttl: first 3 authenticated requests succeed", statuses == [200, 200, 200], str(statuses))
    expired = client.get(f"/entry/{code}", follow_redirects=False)
    check("ttl: 4th request redirects to /login?expired=1",
          expired.status_code == 303 and expired.headers["location"] == "/login?expired=1")
    page = dom(client.get("/login?expired=1").text)
    notice = page.by_class("portal-notice")
    check("ttl: login page shows .portal-notice (not .portal-error)",
          bool(notice) and "expired" in notice[0].text.lower() and not page.by_class("portal-error"))
    after = client.get("/courses", follow_redirects=False)
    check("ttl: session is gone afterwards (plain /login redirect)",
          after.status_code == 303 and after.headers["location"] == "/login")
    check("ttl: stats count the expiry", stats(client)["sessions_expired"] == 1)
    login(client)
    check("ttl: signing in again works", client.get("/courses").status_code == 200)


def test_dynamic_ids(client: TestClient) -> None:
    reset(client)
    code = "TDY-IA1"
    enrollments = make_sheet(client, code, 4)
    chaos(client, dynamic_ids=True, seed=7)

    page = dom(client.get("/login").text)
    labels = {lbl.text: lbl.attrs["for"] for lbl in page.find_all("label")}
    user_input = by_id(page, labels["User ID"])
    pass_input = by_id(page, labels["Password"])
    sign_in = button(page, "Sign In")
    check("dynamic: login ids/names are randomised",
          by_id(page, "username") is None and by_id(page, "btn-login") is None
          and user_input.attrs["name"].startswith("f_") and sign_in.attrs["id"] != "btn-login")
    check("dynamic: labels still point at the inputs",
          user_input is not None and pass_input is not None
          and pass_input.attrs.get("type") == "password")
    data = {user_input.attrs["name"]: "examcell", pass_input.attrs["name"]: "portal123",
            "form_key": page.find("input", name="form_key").attrs["value"]}
    signed = client.post("/login", data=data, follow_redirects=False)
    check("dynamic: sign-in with the random field names works",
          signed.status_code == 303 and signed.headers["location"] == "/courses")

    first_render = dom(client.get(f"/entry/{code}").text)
    page = dom(client.get(f"/entry/{code}").text)
    table = page.by_class("grid", "table")[0]
    rows = entry_rows(page)
    preview_button = button(page, "Save & Preview")
    check("dynamic: entry table id is random, class grid kept",
          by_id(page, "marks-table") is None and table.attrs["id"].startswith("marks-table-"))
    check("dynamic: rows lose data-enrollment, enrollment text kept",
          not page.find_all("tr", data_enrollment=True) and sorted(rows) == enrollments)
    check("dynamic: inputs get random f_ names, not marks_",
          all(i.attrs["name"].startswith("f_") for i in rows.values())
          and page.find("input", name=f"marks_{enrollments[0]}") is None)
    check("dynamic: names differ between renders",
          entry_rows(first_render)[enrollments[0]].attrs["name"] != rows[enrollments[0]].attrs["name"])
    check("dynamic: preview button keeps its value but not its id",
          preview_button is not None and preview_button.attrs["id"] != "btn-preview")
    check("dynamic: #session-user stays", by_id(page, "session-user") is not None)

    marks = dict(zip(enrollments, ["11", "AB", "", "39"]))
    form = {rows[e].attrs["name"]: v for e, v in marks.items()}
    confirm = client.post(page.find("form").attrs["action"], data=form)
    page = dom(confirm.text)
    shown = {tr.attrs["data-enrollment"]: tr.find_all("td")[3].text
             for tr in by_id(page, "confirm-table").find_all("tr", data_enrollment=True)}
    expected = {e: v for e, v in marks.items() if v}
    check("dynamic: posted random names map back to the right enrollments", shown == expected, str(shown))
    check("dynamic: confirm page keeps #btn-final-submit", by_id(page, "btn-final-submit") is not None)

    stale = client.post(f"/entry/{code}/preview", data={"f_doesnotexist": "5"})
    check("dynamic: unknown field names are ignored (nothing new entered)",
          stale.status_code == 400 and "No marks were entered" in stale.text)

    confirm_fields = {n.attrs["name"]: n.attrs["value"] for n in page.find_all("input", type="hidden")}
    done = dom(client.post(f"/entry/{code}/submit", data=confirm_fields).text)
    check("dynamic: success page keeps #submission-success and #reference-number",
          by_id(done, "submission-success") is not None and by_id(done, "reference-number") is not None)
    records = dom(client.get(f"/records/{code}").text)
    check("dynamic: records page keeps #records-table rows with data-enrollment",
          len(by_id(records, "records-table").find_all("tr", data_enrollment=True)) == 3)

    chaos(client, page_size=2)
    page = dom(client.get(f"/entry/{code}").text)
    nxt = button(page, "Save & Next")
    check("dynamic+paging: Save & Next keeps its value, random id, real formaction",
          nxt is not None and nxt.attrs["id"].startswith("btn-save-next-")
          and nxt.attrs["formaction"] == f"/entry/{code}/save?page=1"
          and by_id(page, "page-indicator").text == "Page 1 of 2")


def test_csrf(client: TestClient) -> None:
    reset(client)
    code = "TCS-IA1"
    enrollments = make_sheet(client, code, 2)
    chaos(client, csrf=True)
    login(client)

    page = dom(client.get(f"/entry/{code}").text)
    field = page.find("input", name="csrf_token")
    check("csrf: entry form carries a hidden csrf_token",
          field is not None and field.attrs.get("type") == "hidden" and field.attrs.get("value"))
    token = field.attrs["value"]
    marks = {f"marks_{enrollments[0]}": "9"}
    check("csrf: preview without the token -> 403",
          client.post(f"/entry/{code}/preview", data=marks).status_code == 403)
    check("csrf: save with a wrong token -> 403",
          client.post(f"/entry/{code}/save", data=dict(marks, csrf_token="forged"),
                      follow_redirects=False).status_code == 403)
    confirm = client.post(f"/entry/{code}/preview", data=dict(marks, csrf_token=token))
    page = dom(confirm.text)
    check("csrf: preview with the token -> confirm page",
          confirm.status_code == 200 and by_id(page, "confirm-table") is not None)
    fields = {n.attrs["name"]: n.attrs["value"] for n in page.find_all("input", type="hidden")}
    check("csrf: confirm form carries the token", fields.get("csrf_token") == token)
    without = {k: v for k, v in fields.items() if k != "csrf_token"}
    check("csrf: final submit without the token -> 403",
          client.post(f"/entry/{code}/submit", data=without).status_code == 403)
    done = client.post(f"/entry/{code}/submit", data=fields)
    check("csrf: final submit with the token succeeds",
          done.status_code == 200 and by_id(dom(done.text), "submission-success") is not None)


def test_latency_and_reset(client: TestClient) -> None:
    reset(client)
    chaos(client, latency_ms=[120, 120])
    started = time.perf_counter()
    client.get("/login")
    slow = time.perf_counter() - started
    started = time.perf_counter()
    client.get("/__dev/chaos", headers=TOKEN)
    fast = time.perf_counter() - started
    check("latency: portal pages are delayed", slow >= 0.12, f"{slow:.3f}s")
    check("latency: /__dev endpoints are not delayed", fast < 0.12, f"{fast:.3f}s")

    chaos(client, page_size=2, dynamic_ids=True, csrf=True, error_rate=0.3, seed=5,
          session_ttl_requests=10)
    restored = client.post("/__dev/chaos/reset", headers=TOKEN).json()
    check("reset: chaos/reset restores the defaults", restored == portal.CHAOS_DEFAULTS, str(restored))
    code = "TRS-IA1"
    make_sheet(client, code, 3)
    login(client)
    page = dom(client.get(f"/entry/{code}").text)
    check("reset: entry page back to v1 (stable ids, one page, no csrf)",
          by_id(page, "marks-table") is not None and by_id(page, "page-indicator") is None
          and len(page.find_all("tr", data_enrollment=True)) == 3
          and page.find("input", name="csrf_token") is None)

    counters = stats(client)
    check("stats: requests are counted", counters["requests"] > 0)
    zeroed = client.post("/__dev/stats/reset", headers=TOKEN).json()
    check("stats: reset zeroes every counter",
          set(zeroed) == set(portal.STAT_KEYS) and not any(zeroed.values()), str(zeroed))


def test_env_seeding() -> None:
    os.environ["PORTAL_CHAOS"] = '{"page_size": 25, "latency_ms": 40, "seed": 3}'
    controller = portal.ChaosController(portal._chaos_from_env())
    check("env: PORTAL_CHAOS seeds the config",
          controller.get("page_size") == 25 and controller.get("latency_ms") == [40, 40]
          and controller.get("seed") == 3)
    os.environ["PORTAL_CHAOS"] = '{"error_rate": "lots"}'
    try:
        portal._chaos_from_env()
        rejected = False
    except RuntimeError:
        rejected = True
    check("env: invalid PORTAL_CHAOS fails loudly", rejected)
    os.environ.pop("PORTAL_CHAOS")


def main() -> int:
    print(f"mock portal tests - database {DB_FILE}", flush=True)
    with TestClient(portal.app) as admin:
        test_token_guard(admin)
        for test in (test_v1_flow, test_pagination, test_error_rate, test_seed_reproducible,
                     test_session_ttl, test_dynamic_ids, test_csrf, test_latency_and_reset):
            # A fresh client per test: its own cookie jar, so sessions never leak.
            with TestClient(portal.app) as client:
                try:
                    test(client)
                except Exception as exc:  # report and continue with the next test
                    check(f"{test.__name__} raised {type(exc).__name__}: {exc}", False)
        admin.post("/__dev/chaos/reset", headers=TOKEN)
    test_env_seeding()
    print(f"\n{'ALL PASSED' if not FAILURES else f'{len(FAILURES)} FAILED'}", flush=True)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
