"""Generate a synthetic demo catalog so a fresh install has content.

All sample media is generated on the fly (gradients, shapes, labelled
cards) so there is no bundled binary and nothing proprietary. Run with::

    python -m keepstack seed [--search-demo]
"""
from __future__ import annotations

import io
import random
import uuid as uuidlib

from PIL import Image, ImageDraw, ImageFont

from . import ingest
from .auth import hash_password
from .audit import now_iso
from .db import get_conn, init_db, transaction

random.seed(7)  # deterministic demo set

_PALETTES = [
    ((94, 132, 247), (24, 28, 38)), ((70, 192, 138), (18, 30, 26)),
    ((242, 96, 122), (34, 18, 24)), ((220, 160, 60), (32, 26, 14)),
    ((150, 110, 220), (24, 18, 34)), ((60, 180, 200), (14, 28, 30)),
]
_SUBJECTS = [
    ("City skyline at dusk", ["architecture", "city", "skyline"]),
    ("Mountain trail map", ["map", "outdoors", "terrain"]),
    ("Quarterly report cover", ["document", "report", "finance"]),
    ("Public transit poster", ["poster", "transit", "civic"]),
    ("Coastal survey photo", ["coast", "survey", "environment"]),
    ("Heritage building facade", ["heritage", "architecture", "history"]),
    ("Park event banner", ["event", "park", "community"]),
    ("Census infographic", ["infographic", "data", "census"]),
    ("River watershed diagram", ["diagram", "water", "environment"]),
    ("Municipal logo mark", ["logo", "brand", "civic"]),
    ("Road maintenance notice", ["notice", "roads", "public-works"]),
    ("Library reading room", ["library", "interior", "culture"]),
]


def _make_image(idx: int, label: str) -> bytes:
    fg, bg = _PALETTES[idx % len(_PALETTES)]
    w, h = random.choice([(1200, 800), (800, 1200), (1000, 1000)])
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    # soft geometric composition
    for _ in range(6):
        x0, y0 = random.randint(-100, w), random.randint(-100, h)
        r = random.randint(120, 480)
        shade = tuple(min(255, c + random.randint(-30, 40)) for c in fg)
        draw.ellipse([x0, y0, x0 + r, y0 + r], fill=shade)
    draw.rectangle([0, h - 150, w, h], fill=(0, 0, 0))
    try:
        font = ImageFont.truetype("arial.ttf", 44)
    except Exception:
        font = ImageFont.load_default()
    # Centered so the caption survives the square centre-crop used by thumbnails.
    draw.text((w / 2, h - 75), label, font=font, fill=(255, 255, 255), anchor="mm")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def run_seed(*, search_demo: bool = False) -> None:
    init_db()
    conn = get_conn()
    # ensure admin exists (startup hook normally does this, but seed runs standalone)
    if not conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]:
        conn.execute(
            "INSERT INTO users (username, email, full_name, password_hash, role, is_active, created_at) "
            "VALUES ('admin','admin@example.org','Administrator',?, 'admin', 1, ?)",
            (hash_password("admin"), now_iso()))
        conn.commit()
    admin = dict(conn.execute("SELECT * FROM users WHERE username='admin'").fetchone())

    # demo collaborators
    for uname, role in [("curator", "editor"), ("contributor", "contributor"), ("viewer", "viewer")]:
        if not conn.execute("SELECT 1 FROM users WHERE username=?", (uname,)).fetchone():
            conn.execute(
                "INSERT INTO users (username, password_hash, role, is_active, created_at) VALUES (?,?,?,1,?)",
                (uname, hash_password("demo1234"), role, now_iso()))
    conn.commit()

    created = []
    print("Generating synthetic assets...")
    for i, (label, tags) in enumerate(_SUBJECTS):
        for variant in range(2):  # two variants each -> 24 assets
            data = _make_image(i + variant, label)
            asset = ingest.ingest_stream(io.BytesIO(data), f"{label.lower().replace(' ', '_')}_{variant+1}.jpg",
                                         user=admin, run_ai=True, title=label if variant == 0 else f"{label} (alt)")
            for t in tags:
                conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (t,))
                tid = conn.execute("SELECT id FROM tags WHERE name=?", (t,)).fetchone()["id"]
                conn.execute("INSERT OR IGNORE INTO asset_tags (asset_id, tag_id, source) VALUES (?,?, 'manual')",
                             (asset["id"], tid))
            conn.commit()
            ingest.reindex_fts(asset["id"])
            ingest.reindex_embedding(asset["id"])
            created.append(asset["id"])

    # collections
    cols = {}
    for name, desc in [("Civic Communications", "Posters, banners, notices for public outreach"),
                       ("Environment & Survey", "Coastal, watershed, and terrain imagery"),
                       ("Heritage & Culture", "Buildings, libraries, and cultural assets")]:
        cur = conn.execute(
            "INSERT INTO collections (uuid, name, description, kind, created_by, created_at) VALUES (?,?,?, 'folder', ?, ?)",
            (str(uuidlib.uuid4()), name, desc, admin["id"], now_iso()))
        cols[name] = cur.lastrowid
    conn.commit()
    # distribute assets across collections by tag affinity
    for aid in created:
        row = conn.execute(
            "SELECT GROUP_CONCAT(t.name) g FROM asset_tags at JOIN tags t ON t.id=at.tag_id WHERE at.asset_id=?",
            (aid,)).fetchone()
        g = (row["g"] or "")
        target = None
        if any(k in g for k in ("civic", "poster", "notice", "event", "logo", "transit", "roads")):
            target = cols["Civic Communications"]
        elif any(k in g for k in ("environment", "coast", "water", "survey", "terrain", "outdoors")):
            target = cols["Environment & Survey"]
        elif any(k in g for k in ("heritage", "history", "library", "culture")):
            target = cols["Heritage & Culture"]
        if target:
            conn.execute("INSERT OR IGNORE INTO collection_assets (collection_id, asset_id, added_at) VALUES (?,?,?)",
                         (target, aid, now_iso()))
    conn.commit()

    print(f"Seeded {len(created)} assets, {len(cols)} collections, and demo users.")
    if search_demo:
        _seed_search_demo(admin, cols["Environment & Survey"])
    print("Sign in as admin/admin (also: curator, contributor, viewer / demo1234).")


def _seed_search_demo(admin: dict, other_collection: int) -> None:
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO collections (uuid, name, description, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
            (str(uuidlib.uuid4()), "Harbor Outreach", "Sample assets for the search exercise", admin["id"], now_iso()),
        )
        collection_id = cur.lastrowid

    approved = ("approved", "campaign")
    samples = [
        (f"Harbor outreach {i:02}", approved, collection_id, "active")
        for i in range(1, 31)
    ] + [
        ("Harbor internal draft", (*approved, "internal"), collection_id, "active"),
        ("Harbor unapproved", ("campaign",), collection_id, "active"),
        ("Hilltop outreach", approved, collection_id, "active"),
        ("Harbor elsewhere", approved, other_collection, "active"),
        ("Harbor deleted", approved, collection_id, "deleted"),
    ]
    for i, (title, tags, cid, status) in enumerate(samples, start=1):
        asset = ingest.ingest_stream(
            io.BytesIO(_make_image(i, title)), f"quiz-sample-{i:02}.jpg", user=admin, run_ai=False, title=title,
        )
        day = 1 if i <= 2 else 2 if i <= 27 else 3
        date = f"2026-06-{day:02}T09:00:00Z"
        description = '港口宣传，"已审核"\n第二行, Harbor outreach' if i == 1 else title
        if i == 1:
            tags = (*tags, 'press, "港口"')
        with transaction() as conn:
            conn.execute("UPDATE assets SET description = ?, created_at = ?, status = ? WHERE id = ?",
                         (description, date, status, asset["id"]))
            for tag in tags:
                conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag,))
                conn.execute(
                    "INSERT OR IGNORE INTO asset_tags (asset_id, tag_id) SELECT ?, id FROM tags WHERE name = ?",
                    (asset["id"], tag),
                )
            conn.execute("INSERT OR IGNORE INTO collection_assets (collection_id, asset_id) VALUES (?, ?)",
                         (cid, asset["id"]))
            ingest.reindex_fts(asset["id"], conn=conn)
    print("Seeded Harbor Outreach with 30 matching assets and five sample exclusions.")


if __name__ == "__main__":
    run_seed()
