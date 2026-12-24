"""One look for the whole app, after the apps people use for these things.

Looked at before drawing it: AniList, Webtoon and Kitsu. What they share is
that the covers are the design: large and borderless, in rows under a plain
bold heading, with a quiet title beneath and one accent colour. Nothing is
drawn on the art. To that is added what this app is for, an offline library
filled in bulk: what is on the drive, what is still coming, and where reading
stopped.

Added after each page's own styles, so the Reader, Tools and Downloads share
the same ground, text and accent.
"""

THEME_CSS = """
  /* ===== the shared look (see server/theme.py) ===== */
  :root {
    --bg: #101114; --bar: rgba(16, 17, 20, .92); --panel: #17191e; --raised: #1f2228;
    --line: #262930; --text: #e9eaee; --dim: #a9adb8; --faint: #8a8e99;
    --lamp: #f2b84b; --lamp-ink: #191204; --link: #9cc8ff;
    --ink: #101114; --shelf: #14161a; --paper: #e9eaee; --lamp-deep: #d99a26;
    --serif: "Segoe UI Variable Display", "Segoe UI", system-ui, -apple-system, Roboto, sans-serif;
  }
  h1, h2, .brand, #novel-title, .libcard h3 { font-family: var(--serif); font-weight: 700; letter-spacing: 0; }

  /* ----- the Reader's library home ----- */
  #lib-home { margin-bottom: 8px; }
  .home-hero {
    border-radius: 14px; overflow: hidden; display: grid; grid-template-columns: 1.55fr 1fr;
    min-height: 300px; background: var(--panel);
  }
  .home-now {
    position: relative; padding: 30px 32px; display: flex; gap: 26px; align-items: flex-end; overflow: hidden;
    background: linear-gradient(115deg, #3a2a3f, #2a2230 60%, var(--panel));
  }
  .home-now .wash { position: absolute; inset: -40px; background-size: cover; background-position: center; filter: blur(36px) brightness(.5); opacity: .9; }
  .home-now > * { position: relative; }
  .home-now img.big { width: 164px; flex: none; aspect-ratio: 2 / 3; object-fit: cover; border-radius: 8px; box-shadow: 0 14px 34px -12px rgba(0,0,0,.9); background: var(--raised); }
  .home-now .kicker { font-size: 13.5px; color: rgba(255,255,255,.78); font-weight: 600; }
  .home-now h2 { font-size: 34px; line-height: 1.12; margin: 6px 0 8px; color: #fff; }
  .home-now .where { color: rgba(255,255,255,.82); margin-bottom: 14px; }
  .home-now .meter { height: 5px; background: rgba(255,255,255,.2); border-radius: 3px; max-width: 360px; margin-bottom: 18px; }
  .home-now .meter i { display: block; height: 100%; background: var(--lamp); border-radius: 3px; }
  .home-now button { margin: 0 10px 0 0; padding: 11px 20px; border-radius: 8px; font-weight: 700; }
  .home-now button.ghost { background: rgba(255,255,255,.14); color: #fff; font-weight: 600; }
  /* a billboard, as the apps for films open on: one title, wide, with what it is about */
  .wrap:has(#view-library:not(.hidden)) { max-width: 1680px; }
  .home-hero { min-height: 420px; }
  .home-hero.solo { grid-template-columns: 1fr; }
  .home-now::after { content: ""; position: absolute; inset: 0; background: linear-gradient(90deg, rgba(16,17,20,.72), rgba(16,17,20,.15) 70%), linear-gradient(0deg, rgba(16,17,20,.7), transparent 45%); }
  .home-now > img.big, .home-now > div:last-child { z-index: 1; }
  .home-now .about { color: rgba(255,255,255,.84); max-width: 62ch; margin: 0 0 18px; line-height: 1.5; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
  .home-next { padding: 20px 22px; min-width: 0; }
  .home-next h3 { margin: 0 0 10px; font-size: 14px; color: var(--dim); font-weight: 600; }
  .home-mini { display: flex; gap: 14px; align-items: center; padding: 8px; border-radius: 10px; cursor: pointer; }
  .home-mini:hover { background: var(--raised); }
  .home-mini img { width: 44px; flex: none; aspect-ratio: 2 / 3; object-fit: cover; border-radius: 5px; background: var(--raised); }
  .home-mini .t { min-width: 0; flex: 1; }
  .home-mini b { display: block; font-weight: 600; font-size: 14.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .home-mini small { color: var(--faint); font-size: 12.5px; }
  .home-mini .pm { width: 64px; flex: none; height: 4px; background: var(--line); border-radius: 2px; }
  .home-mini .pm i { display: block; height: 100%; background: var(--lamp); border-radius: 2px; }
  /* what is on the drive, and what is still coming */
  .home-disk { display: flex; gap: 26px; align-items: center; flex-wrap: wrap; margin-top: 14px; padding: 14px 20px; background: var(--panel); border-radius: 12px; }
  .home-disk .fact b { display: block; font-size: 19px; font-weight: 700; }
  .home-disk .fact small { color: var(--faint); font-size: 12.5px; }
  .home-disk .jobs { flex: 1; min-width: 260px; display: grid; gap: 8px; border-left: 1px solid var(--line); padding-left: 26px; }
  .home-job { display: grid; grid-template-columns: minmax(0, 1.3fr) 2fr auto; gap: 14px; align-items: center; font-size: 13.5px; }
  .home-job span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .home-job .m { height: 5px; background: var(--line); border-radius: 3px; }
  .home-job .m i { display: block; height: 100%; background: var(--good, #7fd1a5); border-radius: 3px; }
  .home-job small { color: var(--faint); }
  .home-disk a { color: var(--lamp); font-weight: 600; font-size: 13.5px; text-decoration: none; }
  /* the five kinds, with how many of each */
  .home-kinds { display: flex; gap: 4px; flex-wrap: wrap; padding-top: 18px; border-bottom: 1px solid var(--line); margin-bottom: 8px; }
  .home-kinds button { margin: 0; background: none; border: 0; border-bottom: 2px solid transparent; border-radius: 0; padding: 10px 14px 12px; color: var(--dim); font-weight: 600; font-size: 15px; }
  .home-kinds button span { color: var(--faint); font-weight: 500; margin-left: 6px; font-size: 13px; }
  .home-kinds button:hover { color: var(--text); filter: none; }
  .home-kinds button[aria-pressed="true"] { color: var(--text); border-bottom-color: var(--lamp); }
  .home-row { padding-top: 20px; }
  .home-row h2 { font-size: 20px; margin: 0 0 12px; display: flex; align-items: baseline; gap: 10px; }
  .home-row h2 .n { font-size: 13px; font-weight: 500; color: var(--faint); }
  .home-row h2 a { margin-left: auto; font-size: 13.5px; font-weight: 600; color: var(--lamp); cursor: pointer; }
  .home-strip { display: flex; gap: 18px; overflow-x: auto; padding-bottom: 10px; scroll-snap-type: x proximity; scrollbar-width: thin; }
  .home-item { flex: 0 0 168px; width: 168px; cursor: pointer; scroll-snap-align: start; }
  .home-item .art { position: relative; }
  .home-item img, .home-mini img, .home-now img.big, #view-novel #novel-cover { border: 0; outline: 0; }
  .home-item img { width: 100%; aspect-ratio: 2 / 3; object-fit: cover; display: block; border-radius: 7px; background: linear-gradient(160deg, var(--raised), var(--panel)); box-shadow: 0 8px 22px -10px rgba(0,0,0,.8); transition: transform .15s ease; }
  /* a cover comes forward under the pointer; the strip leaves it room to */
  .home-strip { padding: 14px 0; margin-top: -14px; }
  .home-item:first-child { transform-origin: left center; }
  .home-item { transition: transform .18s ease; }
  .home-item:hover, .home-item:focus-visible { transform: scale(1.06); z-index: 2; }
  @media (min-width: 1300px) { .home-item { flex-basis: 196px; width: 196px; } .home-now h2 { font-size: 44px; } .home-now img.big { width: 190px; } }
  .home-item em { position: absolute; left: 8px; top: 8px; background: var(--lamp); color: var(--lamp-ink); font-style: normal; font-weight: 700; font-size: 12px; padding: 2px 8px; border-radius: 999px; }
  .home-item .bar { height: 3px; background: var(--line); border-radius: 2px; margin-top: 7px; }
  .home-item .bar i { display: block; height: 100%; background: var(--lamp); border-radius: 2px; }
  .home-item b { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; margin-top: 9px; font-weight: 600; font-size: 14.5px; line-height: 1.3; }
  .home-item small { display: block; color: var(--faint); font-size: 12.5px; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .home-item small.part { color: var(--warn, #f0b46a); }
  /* with the home showing, the rows are the library: the full list comes with a kind, a search or a filter */
  #view-library.at-home #lib-list, #view-library.at-home #lib-status, #view-library.at-home #lib-cats,
  #view-library #lib-continue-wrap { display: none; }
  #view-library.at-home .toolbar:not(.filters) { margin-top: 4px; }

  /* the tag shortcuts belong with the filters: shown when they are open */
  #lib-cats { display: none; }
  #view-library.filters-open #lib-cats { display: flex; }

  /* ----- the full list as covers: the same cards as the home rows ----- */
  .libcard .gline { display: none; }
  #lib-list.grid { grid-template-columns: repeat(auto-fill, minmax(168px, 1fr)); gap: 28px 18px; }
  #lib-list.grid .libcard { background: none; border: 0; box-shadow: none; padding: 0; outline-offset: 4px; }
  #lib-list.grid .libcard .cover {
    border: 0; border-radius: 7px; box-shadow: 0 8px 22px -10px rgba(0,0,0,.8); transition: transform .15s ease;
    background: linear-gradient(160deg, var(--raised), var(--panel));
  }
  /* as on home: the whole card comes forward, over its neighbours */
  #lib-list.grid .libcard { transition: transform .18s ease; }
  #lib-list.grid .libcard:hover, #lib-list.grid .libcard:focus-visible { transform: scale(1.05); z-index: 2; }
  #lib-list.grid .libcard:hover .cover { transform: none; box-shadow: 0 16px 34px -12px rgba(0,0,0,.95); }
  @media (min-width: 1300px) { #lib-list.grid { grid-template-columns: repeat(auto-fill, minmax(196px, 1fr)); } }
  .kind-top { border-radius: 14px; min-height: 210px; }
  .kind-top h2 { font-size: 44px; } .kind-top .where { margin-bottom: 0; }
  #lib-list.grid .libcard h3 {
    font-family: inherit; font-size: 14.5px; font-weight: 600; line-height: 1.3; margin: 9px 0 0;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  /* badges, author and source, the resume line and tags: the list view has them */
  #lib-list.grid .libcard h3 .badge, #lib-list.grid .libcard .meta, #lib-list.grid .libcard .tags { display: none; }
  #lib-list.grid .libcard .gline {
    display: block; color: var(--faint); font-size: 12.5px; margin-top: 2px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  #lib-list.grid .libcard .gline.part { color: var(--warn, #f0b46a); }
  .libcard .gtag { display: none; }
  #lib-list.grid .libcard .gtag {
    display: block; position: absolute; left: 8px; top: 8px; font-style: normal; font-weight: 700; font-size: 12px;
    padding: 2px 8px; border-radius: 999px; background: var(--lamp); color: var(--lamp-ink); pointer-events: none;
  }
  #lib-list.grid .libcard.away .gtag { background: var(--raised); color: var(--text); }
  #lib-list.grid .libcard .progress { height: 3px; margin: 7px 0 0; border-radius: 2px; background: var(--line); order: -1; }
  /* the star only when pointing at the card, or when it is a favourite */
  #lib-list.grid .libcard .fav-star { opacity: 0; transition: opacity .12s; }
  #lib-list.grid .libcard:hover .fav-star, #lib-list.grid .libcard .fav-star.on { opacity: 1; }
  @media (hover: none) { #lib-list.grid .libcard .fav-star { opacity: 1; } }

  /* ----- a series' page: a banner, the cover over its edge, one thing to press ----- */
  #novel-banner { height: 240px; margin: -8px 0 0; border-radius: 14px; overflow: hidden; position: relative; background: linear-gradient(120deg, #3a2a3f, #2a2230 60%, var(--panel)); }
  #novel-banner i { position: absolute; inset: -40px; background-size: cover; background-position: center 30%; filter: blur(30px) brightness(.55); }
  #view-novel #novel-cover { float: left; width: 200px; height: auto; aspect-ratio: 2 / 3; object-fit: cover; margin: -110px 28px 14px 24px; position: relative; border-radius: 8px; border: 0; box-shadow: 0 14px 34px -12px rgba(0,0,0,.9); }
  #view-novel #novel-title { font-size: 32px; line-height: 1.15; margin: 18px 0 6px; }
  /* the title page opens as home does: the title over a wide wash of its cover, and one button */
  #view-novel { max-width: 1280px; position: relative; z-index: 0; }
  #novel-banner { height: 400px; margin-bottom: -300px; z-index: -1; }
  #novel-banner::after { content: ""; position: absolute; inset: 0; background: linear-gradient(0deg, var(--bg), rgba(16,17,20,0) 75%), linear-gradient(90deg, rgba(16,17,20,.55), rgba(16,17,20,0) 70%); }
  #view-novel #novel-cover { width: 220px; margin: 0 32px 18px 32px; }
  #view-novel #novel-title { overflow-wrap: anywhere; font-size: 46px; margin: 50px 0 10px; color: #fff; text-shadow: 0 2px 18px rgba(0,0,0,.55); }
  #view-novel #novel-meta { color: rgba(255,255,255,.84); font-size: 15px; margin-bottom: 16px; }
  #view-novel #fav-btn { background: rgba(255,255,255,.14); color: #fff; padding: 11px 18px; border-radius: 8px; font-weight: 600; }
  /* the light themes: dark words over a pale wash, as the wash fades into a pale page */
  body.t-light #novel-banner, body.t-sepia #novel-banner { background: var(--raised); }
  body.t-light #novel-banner i, body.t-sepia #novel-banner i { filter: blur(30px) opacity(.3); }
  body.t-light #novel-banner::after, body.t-sepia #novel-banner::after { background: linear-gradient(0deg, var(--bg), transparent 75%); }
  body.t-light #view-novel #novel-title, body.t-sepia #view-novel #novel-title { color: var(--text); text-shadow: none; }
  body.t-light #view-novel #novel-meta, body.t-sepia #view-novel #novel-meta { color: var(--text); }
  body.t-light #view-novel #fav-btn, body.t-sepia #view-novel #fav-btn { background: var(--raised); color: var(--text); }
  #view-novel #novel-synopsis { font-size: 16px; }
  #view-novel #continue-btn { background: var(--lamp); color: var(--lamp-ink); font-weight: 700; padding: 11px 20px; border-radius: 8px; }
  @media (max-width: 720px) {
    .home-hero { grid-template-columns: 1fr; } .home-now { padding: 20px; gap: 16px; } .home-now img.big { width: 104px; } .home-now h2 { font-size: 24px; }
    #lib-list.grid { grid-template-columns: repeat(auto-fill, minmax(104px, 1fr)); gap: 18px 12px; }
    .kind-top { min-height: 130px; } .kind-top h2 { font-size: 30px; }
    .home-item { flex-basis: 128px; width: 128px; }
    .home-kinds { flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none; }
    .home-kinds button { flex: none; padding: 10px 10px 12px; }
    #novel-banner { height: 240px; margin-bottom: -200px; } #view-novel #novel-cover { width: 120px; margin: 0 16px 10px 10px; } #view-novel #novel-title { font-size: 24px; margin-top: 8px; }
    #view-novel #continue-btn, #view-novel #fav-btn { padding: 9px 12px; margin: 0 6px 8px 0 !important; }
  }
  @media (prefers-reduced-motion: reduce) { .home-item, .home-item img { transition: none; } .home-item:hover { transform: none; } #lib-list.grid .libcard { transition: none; } #lib-list.grid .libcard:hover { transform: none; } }
"""

DOWNLOADS_CSS = """
  body { background: var(--bg); color: var(--text); }
  .card { background: var(--panel); border-color: var(--line); }
  .progress > div, .progress .fill { background: var(--lamp); }
"""

TOOLS_CSS = """
  /* Tools opens as the Reader does: each page's name, large, over a wide wash */
  .shell { overflow-x: clip; }
  .page { max-width: 1480px; position: relative; padding-top: 72px; z-index: 0; }
  .page::before {
    content: ""; position: absolute; top: 0; left: 0; width: 100vw; height: 340px; z-index: -1; pointer-events: none;
    background: linear-gradient(0deg, var(--bg), rgba(16,17,20,0) 85%), linear-gradient(115deg, #3a2a3f, #2a2230 50%, #1c2a35);
  }
  .pane > h2 { font-weight: 700; font-size: 32px; }
  .pane > h2:first-child { font-size: 44px; line-height: 1.12; color: #fff; margin-bottom: 12px; }
  .pane > p.hint:first-of-type { color: rgba(255,255,255,.84); }
  /* forms stay a readable width; the covers use all there is */
  .pane:not(.pick), .page > .notice, .activity { max-width: 880px; }
  textarea {
    width: 100%; padding: 11px 13px; border-radius: 8px; border: 1px solid var(--line);
    background: var(--ink); color: var(--paper); font: inherit; resize: vertical;
  }
  textarea::placeholder { color: var(--faint); }
  .pick-grid { grid-template-columns: repeat(auto-fill, minmax(168px, 1fr)); gap: 26px 18px; }
  button.pick-card { background: none; border: 0; border-radius: 8px; overflow: visible; transition: transform .18s ease; }
  button.pick-card:hover, button.pick-card:focus-visible { background: none; transform: scale(1.05); z-index: 2; }
  button.pick-card .pick-art { border-radius: 7px; overflow: hidden; box-shadow: 0 8px 22px -10px rgba(0,0,0,.8); }
  .pick-card .pick-name, .pick-card .pick-info { padding-left: 0; padding-right: 0; }
  .pick-card .pick-more { margin-left: 0; }
  button.pick-card[aria-pressed="true"] { box-shadow: none; }
  button.pick-card[aria-pressed="true"] .pick-art { box-shadow: 0 0 0 3px var(--kind); }
  @media (max-width: 820px) {
    .page { padding-top: 26px; } .page::before { height: 220px; }
    .pane > h2 { font-size: 24px; } .pane > h2:first-child { font-size: 30px; }
    .pick-grid { grid-template-columns: repeat(auto-fill, minmax(128px, 1fr)); gap: 20px 14px; }
  }
  @media (prefers-reduced-motion: reduce) { button.pick-card:hover { transform: none; } }
"""


def themed(page: str, extra: str = "") -> str:
    """``page`` with the shared look added after its own styles."""
    return page.replace("</style>", THEME_CSS + extra + "</style>", 1)
