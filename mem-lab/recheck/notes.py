"""Authenticate split ReMe index pages, never reconstruct missing text for the reader."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import re

PART = re.compile(r"\[Part ([1-9]\d*)/([1-9]\d*)\]")
LINK = re.compile(r"- \[\[(daily/\d{4}-\d{2}-\d{2}/([a-zA-Z0-9_-]+)\.md)\]\] name: \2 description: .+")


def digest(text):
    return sha256(text.encode()).hexdigest()


def authenticate_page(text, lookup):
    lines = text.strip().splitlines()
    header = PART.fullmatch(lines[0]) if lines else None
    if not header or int(header[1]) > int(header[2]):
        return None
    proofs = []
    for line in lines[1:]:
        if not line.strip():
            continue
        link = LINK.fullmatch(line)
        if not link or line.count("[[") != 1 or line.count("]]") != 1:
            return None
        proof = lookup(link[1], line)
        if not proof:
            return None
        proofs.append(dict(line=digest(line), **proof))
    return proofs or None


def split_pages(api, base, dest, folder, data, nonce, readout, prior):
    from archived_note import prove
    owner = readout["owner"]
    idx = sorted(data["owners"].values()).index(owner)
    home = api.read(folder / "instances" / f"p{idx}" / "health-before.json")
    sessions = Path(home["home"]) / "bridge-sessions"
    workspace = base / "support/reme" / f"{folder.name}-p{idx}" / "workspace"
    start = datetime.fromisoformat(api.read(folder / "begin.json")["when"]).timestamp()
    cutoff = start + prior[-1]["start"]
    prefix = "mb-" + digest(nonce)[:10] + "-" + home["nonce"] + "-e1-"
    known, snapshot = set(), {}
    for row in prior:
        if row["w"] != owner:
            continue
        if row["op"] == "ingest" and row["out"].get("ok"):
            sid = prefix + digest(owner + row["input"]["session_id"])[:10]
            if any(sessions.glob("**/" + sid + "/session.v4.jsonl.zstd")):
                known.add("dsh-" + digest(sid)[:24])
        if row["op"] == "retrieve":
            for chunk in row["out"].get("chunks", []):
                for line in chunk["text"].splitlines():
                    match = LINK.fullmatch(line)
                    if match and chunk.get("link_sessions", {}).get(match[1]) in known:
                        snapshot[line] = dict(source="prior_snapshot", at=row["start"],
                                              session=chunk["link_sessions"][match[1]])

    def lookup(relative, line):
        if line in snapshot:
            return snapshot[line]
        note = (workspace / relative).resolve()
        index = note.parent.with_suffix(".md").resolve()
        if not all(p.is_relative_to(workspace.resolve()) for p in (note, index)):
            return None
        if note.is_file() and index.is_file() and note.stat().st_mtime < cutoff:
            raw = note.read_text(encoding="utf8")
            header, sep, _ = raw.partition("\n---\n")
            ids = re.findall(r"(?m)^session_id: (dsh-[0-9a-f]{24})$", header)
            lines = index.read_text(encoding="utf8").splitlines()
            # A page boundary can omit the final memory_tags field. No prefix match on descriptions.
            matches = [v for v in lines if v == line or v.startswith(line + " memory_tags: ")]
            if (raw.startswith("---\n") and sep and len(ids) == 1 and ids[0] in known
                    and f"[[session/dialog/{ids[0]}.jsonl]]" in header and len(matches) == 1):
                return dict(source="unchanged_note", session=ids[0], note=api.sha(note),
                            index=api.sha(index), mtime=note.stat().st_mtime)
        # A path may be reused. Require an exact frontmatter read before the query.
        if prove(workspace, relative, known, line, cutoff, dest):
            receipt = dest / (digest(relative + str(cutoff)) + ".json")
            return dict(source="prior_tool", receipt=api.sha(receipt), session=api.read(receipt)["session"])
        return None

    chunks, pages = [], []
    for chunk in readout["out"]["chunks"]:
        if chunk.get("subject_id") is None:
            proofs = authenticate_page(chunk["text"], lookup)
            if proofs:
                pages.append(dict(chunk=digest(chunk["text"]), proofs=proofs))
                chunk = dict(chunk, subject_id=owner)
        chunks.append(chunk)
    return dict(readout, out=dict(readout["out"], chunks=chunks)), dict(
        cutoff=cutoff, owner=owner, pages=pages, known=len(known))
