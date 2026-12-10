"""The Reference page: Kiwix books (Wikipedia, WikiMed, iFixit…) read with no connection.

Served at ``GET /reference``; each book's pages at ``/reference/read/<token>/<book>/<path>``.
The token is in the path, not a query, so a page's relative links and pictures carry it.
The pages are someone else's website, scripts and all: they are served sandboxed, so
they cannot reach the app's sign-in or anything else of the app's.
"""

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from ..context import ctx
from ..exceptions import ServerErrors
from ..services import reference
from .caching import blob_response, text_blob
from .theme import DOWNLOADS_CSS, themed

router = APIRouter()

_SANDBOX = "sandbox allow-scripts allow-popups allow-forms"

_REFERENCE_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>LNCrawl · Reference</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px 16px;
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    background: #0f1115; color: #e6e6e6; line-height: 1.5;
  }
  .wrap { max-width: 980px; margin: 0 auto; }
  h1 { font-size: 22px; margin: 0 0 2px; }
  h2 { font-size: 14px; color: #8b93a1; font-weight: 600; margin: 22px 0 8px; text-transform: uppercase; letter-spacing: .04em; }
  .sub { color: #8b93a1; margin: 0 0 16px; font-size: 14px; }
  a.back {
    display: inline-block; margin: 0 10px 12px 0; text-decoration: none;
    color: #cbd2dd; background: #2a2f3a; padding: 6px 12px; border-radius: 8px;
    font-size: 13px; font-weight: 600;
  }
  .card { background: #171a21; border: 1px solid #262b36; border-radius: 12px; padding: 14px 16px; margin-bottom: 12px; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  input, select {
    padding: 9px 11px; border-radius: 8px; border: 1px solid #303644; background: #0f1115; color: #e6e6e6; font-size: 15px;
  }
  #q { flex: 1; min-width: 200px; }
  button {
    padding: 8px 13px; border: 0; border-radius: 8px; font-size: 13px; font-weight: 600;
    background: #2a2f3a; color: #cbd2dd; cursor: pointer;
  }
  button.primary { background: #3b82f6; color: #fff; }
  button:disabled { opacity: .55; cursor: not-allowed; }
  .books { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 10px; }
  .book { display: flex; gap: 10px; align-items: flex-start; cursor: pointer; }
  .book img { width: 40px; height: 40px; border-radius: 6px; flex: none; background: #262b36; }
  .book .t { font-weight: 600; }
  .muted { color: #8b93a1; font-size: 13px; }
  .err { color: #ff7b72; font-size: 13px; }
  .hit { padding: 8px 4px; border-bottom: 1px solid #262b36; cursor: pointer; }
  .hit:hover { background: #1c2029; }
  #viewer iframe { width: 100%; height: 75vh; border: 0; border-radius: 8px; background: #fff; }
  .progress { height: 6px; background: #262b36; border-radius: 4px; margin: 10px 0 6px; overflow: hidden; }
  .progress span { display: block; height: 100%; background: #3b82f6; width: 0; }
  .hidden { display: none !important; }
</style>
</head>
<body>
<div class="wrap">
  <a class="back" href="/">&larr; App</a>
  <a class="back" href="/reader">📖 Reader</a>
  <a class="back" href="/tools">🛠 Tools</a>
  <h1>Reference</h1>
  <p class="sub">Wikipedia, medicine, repair guides, books and more: read and searched with no connection.</p>

  <div class="card">
    <div class="row">
      <input id="q" type="search" placeholder="Search every reference book…" />
      <select id="q-book"><option value="">All books</option></select>
      <button class="primary" id="q-go">Search</button>
    </div>
    <div id="hits"></div>
  </div>

  <div class="card hidden" id="viewer">
    <div class="row" style="margin-bottom:8px">
      <b id="viewer-title" style="flex:1"></b>
      <button id="viewer-home">Front page</button>
      <a class="back" id="viewer-tab" target="_blank" rel="noopener" style="margin:0">Open in new tab</a>
      <button id="viewer-close">Close</button>
    </div>
    <iframe id="frame" sandbox="allow-scripts allow-popups allow-forms" referrerpolicy="no-referrer"></iframe>
  </div>

  <h2>Your reference books</h2>
  <div id="books" class="books"></div>
  <p class="muted" id="books-note"></p>

  <h2>Get reference books</h2>
  <div class="card">
    <p class="muted" style="margin-top:0">While there is a connection: search the Kiwix catalog and download.
      Big ones take hours; a stopped download carries on where it was. Sizes: Wikipedia in English with
      pictures is about 110 GB, without pictures ("nopic") about 50 GB, the "mini" one a few GB.</p>
    <div class="row">
      <input id="cat-q" type="search" placeholder="e.g. wikipedia, wikimed, ifixit, gutenberg" style="flex:1;min-width:200px" />
      <select id="cat-lang"><option value="eng">English</option><option value="">Any language</option></select>
      <button class="primary" id="cat-go">Search the catalog</button>
    </div>
    <div class="row" style="margin-top:8px" id="cat-picks"></div>
    <div id="dl" class="hidden">
      <div class="progress"><span id="dl-bar"></span></div>
      <div class="row"><span class="muted" id="dl-text" style="flex:1"></span><button id="dl-stop">Stop</button></div>
    </div>
    <div class="err" id="cat-err"></div>
    <div id="cat"></div>
  </div>
</div>
<script>
(function () {
  var KEY = "lncrawl_token";
  try {
    var params = new URLSearchParams(location.search);
    var t = params.get("authToken");
    if (t) {
      localStorage.setItem(KEY, t);
      params.delete("authToken");
      history.replaceState(null, "", location.pathname + (params.toString() ? "?" + params : ""));
    }
  } catch (e) {}
  function token() { try { return localStorage.getItem(KEY) || ""; } catch (e) { return ""; } }
  function api(path, opts) {
    opts = opts || {};
    opts.headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (token()) opts.headers.Authorization = "Bearer " + token();
    return fetch("/api" + path, opts).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
        if (res.status === 401) throw new Error("Please sign in from the Reader first");
        if (!res.ok) throw new Error((data && (data.detail || data.message)) || ("HTTP " + res.status));
        return data;
      });
    });
  }
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function size(n) {
    var u = ["B", "KB", "MB", "GB", "TB"], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(1) : n) + " " + u[i];
  }
  function readUrl(book, path) {
    return "/reference/read/" + encodeURIComponent(token()) + "/" + encodeURIComponent(book) + "/" +
      String(path || "").split("/").map(encodeURIComponent).join("/");
  }

  var books = [];
  function open(book, path, title) {
    var b = books.filter(function (x) { return x.id === book; })[0] || {};
    $("viewer").classList.remove("hidden");
    $("viewer-title").textContent = (title ? title + " · " : "") + (b.title || book);
    $("frame").src = readUrl(book, path);
    $("viewer-tab").href = readUrl(book, path);
    $("viewer-home").onclick = function () { open(book, "", ""); };
    $("viewer").scrollIntoView({ behavior: "smooth" });
  }
  $("viewer-close").addEventListener("click", function () { $("viewer").classList.add("hidden"); $("frame").src = "about:blank"; });

  function icon(img, book) {
    fetch("/api/reference/" + encodeURIComponent(book) + "/icon", { headers: { Authorization: "Bearer " + token() } })
      .then(function (r) { if (!r.ok) throw 0; return r.blob(); })
      .then(function (b) { img.src = URL.createObjectURL(b); })
      .catch(function () { img.style.visibility = "hidden"; });
  }
  function loadBooks() {
    return api("/reference").then(function (r) {
      books = r.books || [];
      var list = $("books"); list.innerHTML = "";
      var pick = $("q-book"); pick.length = 1;
      books.forEach(function (b) {
        var card = el("div", "card book");
        var img = el("img"); img.alt = ""; icon(img, b.id);
        var text = el("div"); text.style.flex = "1";
        text.appendChild(el("div", "t", b.title));
        if (b.description) text.appendChild(el("div", "muted", b.description));
        text.appendChild(el("div", "muted", size(b.size) + " · " + (b.articles || 0).toLocaleString() + " articles" + (b.search ? "" : " · titles only")));
        var del = el("button", "", "Delete"); del.title = "Delete this reference book from the library (admins)";
        del.addEventListener("click", function (ev) {
          ev.stopPropagation();
          if (!confirm("Delete " + b.title + " (" + size(b.size) + ")?")) return;
          api("/reference/" + encodeURIComponent(b.id), { method: "DELETE" }).then(loadBooks).catch(function (e) { alert(e.message); });
        });
        text.appendChild(del);
        card.appendChild(img); card.appendChild(text);
        card.addEventListener("click", function () { open(b.id, "", ""); });
        list.appendChild(card);
        var o = el("option", "", b.title); o.value = b.id; pick.appendChild(o);
      });
      $("books-note").textContent = !r.available
        ? "This build cannot read reference books: it needs Python 3.11 or newer."
        : books.length ? "Kept in " + r.folder + ". Copy .zim files there from another computer to add them."
        : "None yet. Get some below while there is a connection, or copy .zim files into " + r.folder + ".";
    }).catch(function (e) { $("books-note").textContent = e.message; });
  }

  function doSearch() {
    var q = $("q").value.trim(), hits = $("hits");
    if (!q) return;
    hits.innerHTML = ""; hits.appendChild(el("p", "muted", "Searching…"));
    api("/reference/search?q=" + encodeURIComponent(q) + "&book=" + encodeURIComponent($("q-book").value)).then(function (rows) {
      hits.innerHTML = "";
      if (!rows.length) { hits.appendChild(el("p", "muted", books.length ? "Nothing found." : "No reference books to search yet.")); return; }
      rows.forEach(function (r) {
        var row = el("div", "hit");
        row.appendChild(el("div", "", r.title));
        row.appendChild(el("div", "muted", r.book_title));
        row.addEventListener("click", function () { open(r.book, r.path, r.title); });
        hits.appendChild(row);
      });
    }).catch(function (e) { hits.innerHTML = ""; hits.appendChild(el("p", "err", e.message)); });
  }
  $("q-go").addEventListener("click", doSearch);
  $("q").addEventListener("keydown", function (e) { if (e.key === "Enter") doSearch(); });

  // ---- getting books ----
  var dlTimer = null;
  function showDownload(s) {
    var on = !!(s && s.name);
    $("dl").classList.toggle("hidden", !on);
    if (!on) return;
    var pct = s.total ? Math.min(100, 100 * s.done / s.total) : 0;
    $("dl-bar").style.width = pct.toFixed(1) + "%";
    $("dl-text").textContent = s.running
      ? "Downloading " + s.name + ": " + size(s.done) + (s.total ? " of " + size(s.total) : "")
      : s.error ? "Stopped: " + s.error + " (Get it again to carry on)"
      : s.total && s.done >= s.total ? s.name + " is ready." : s.name + " stopped at " + size(s.done) + ": Get it again to carry on.";
    $("dl-stop").classList.toggle("hidden", !s.running);
    if (s.running && !dlTimer) dlTimer = setInterval(loadDownload, 2000);
    if (!s.running && dlTimer) { clearInterval(dlTimer); dlTimer = null; loadBooks(); }
  }
  function loadDownload() { api("/reference/download").then(showDownload).catch(function () {}); }
  $("dl-stop").addEventListener("click", function () { api("/reference/download", { method: "DELETE" }).then(showDownload); });

  function catalog(q) {
    $("cat-err").textContent = ""; var out = $("cat"); out.innerHTML = "";
    out.appendChild(el("p", "muted", "Asking the Kiwix catalog…"));
    api("/reference/catalog?q=" + encodeURIComponent(q) + "&lang=" + encodeURIComponent($("cat-lang").value)).then(function (rows) {
      out.innerHTML = "";
      if (!rows.length) out.appendChild(el("p", "muted", "Nothing in the catalog by that name."));
      rows.forEach(function (r) {
        var row = el("div", "hit"); row.style.cursor = "default";
        var line = el("div", "row");
        var name = el("div", "", r.title); name.style.flex = "1";
        var get = el("button", "primary", "Get" + (r.size ? " (" + size(r.size) + ")" : ""));
        get.addEventListener("click", function () {
          api("/reference/download", { method: "POST", body: JSON.stringify({ url: r.url }) })
            .then(showDownload).catch(function (e) { $("cat-err").textContent = e.message; });
        });
        line.appendChild(name); line.appendChild(get);
        row.appendChild(line);
        row.appendChild(el("div", "muted", [r.summary, r.language, r.url.split("/").pop()].filter(Boolean).join(" · ")));
        out.appendChild(row);
      });
    }).catch(function (e) { out.innerHTML = ""; $("cat-err").textContent = e.message; });
  }
  $("cat-go").addEventListener("click", function () { catalog($("cat-q").value); });
  $("cat-q").addEventListener("keydown", function (e) { if (e.key === "Enter") catalog($("cat-q").value); });
  ["Wikipedia", "WikiMed", "iFixit", "Gutenberg", "Wikivoyage", "Wiktionary"].forEach(function (name) {
    var b = el("button", "", name);
    b.addEventListener("click", function () { $("cat-q").value = name.toLowerCase(); catalog(name.toLowerCase()); });
    $("cat-picks").appendChild(b);
  });

  loadBooks();
  loadDownload();
})();
</script>
</body>
</html>
"""


@router.get("/reference", include_in_schema=False)
async def reference_page(request: Request) -> Response:
    page = text_blob(themed(_REFERENCE_HTML, DOWNLOADS_CSS), "text/html; charset=utf-8")
    return blob_response(request, page, {"Cache-Control": "no-cache"})


@router.get("/reference/read/{token}/{book}/{path:path}", include_in_schema=False)
def read_page(token: str, book: str, path: str = "") -> Response:
    user = ctx.users.verify_token(token, [])
    if not user.is_active:
        raise ServerErrors.inactive_user
    if not path:  # the front page, at its own path: its relative links then lead the right way
        try:
            main = reference.main_path(book)
        except KeyError as error:
            raise ServerErrors.not_found from error
        return RedirectResponse(f"/reference/read/{quote(token)}/{quote(book)}/{quote(main)}")
    try:
        content, kind = reference.item(book, path)
    except KeyError as error:
        raise ServerErrors.not_found from error
    return Response(
        content,
        media_type=kind,
        headers={
            "Content-Security-Policy": _SANDBOX,  # their scripts never run as the app
            "Cache-Control": "private, max-age=86400",
            "Referrer-Policy": "no-referrer",
        },
    )
