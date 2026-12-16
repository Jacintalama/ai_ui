"""Private, versioned evidence for an owner's agent."""
import io
import hashlib
import json
import re
from pathlib import Path
from sqlalchemy import text
from db import session
from document_extract import MAX_PDF_PAGES, extract_text

MAX_BYTES = 8 * 1024 * 1024
MAX_CHARS = 120_000
META = "id::text AS id,title,kind,version,scope,question,updated_at"
OWNER = "user_email=:email AND agent_id=:agent"
# Publishing requires nonempty text. A correction with its content cleared
# preserves only the reply identity and the revision needed to reject stale writes.
PUBLISHED = "text <> ''"


class MissingSource(Exception):
    pass


class StaleSource(Exception):
    pass


class RequestConflict(Exception):
    pass


def clean(value, limit, label):
    value = value.strip()
    if not value or len(value) > limit or re.search(r"[\x00-\x08\x0b\x0e-\x1f]", value):
        raise ValueError(f"{label} must contain 1 to {limit:,} readable characters.")
    return value


def read_file(filename, data):
    if len(data) > MAX_BYTES:
        raise ValueError("Choose a file of 8 MB or less.")
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(data))
            if len(reader.pages) > MAX_PDF_PAGES:
                raise ValueError("Too many pages")
            parts = []
            length = 0
            for page in reader.pages:
                part = page.extract_text() or ""
                length += len(part)
                if length > MAX_CHARS:
                    raise ValueError("Too much text")
                parts.append(part)
            body = "\n".join(parts)
        except Exception as exc:
            raise ValueError("Choose a readable PDF with at most 200 pages and 120,000 characters.") from exc
    elif ext in {".docx", ".md", ".markdown", ".txt"}:
        body = extract_text(data, "docx" if ext == ".docx" else "text", max_chars=MAX_CHARS+1)
        if body.endswith("\n[... truncated]"):
            raise ValueError("The extracted text exceeds 120,000 characters.")
    else:
        raise ValueError("Choose a PDF, Word (.docx), Markdown or plain text file.")
    return clean(body, MAX_CHARS, "Extracted text")


def passages(body):
    while len(body) > 1200:
        end = max(body.rfind("\n", 400, 1200), body.rfind(" ", 400, 1200))
        if end < 0:
            end = 1200
        yield body[:end].strip()
        body = body[end:].lstrip()
    if body:
        yield body


async def list_sources(s, email, agent):
    rows = await s.execute(text(f"SELECT {META} FROM tasks.agent_knowledge_source WHERE {OWNER} AND {PUBLISHED} "
                                "ORDER BY updated_at DESC,id"), {"email": email, "agent": agent})
    return [dict(row) for row in rows.mappings()]


async def source(s, email, agent, source_id, lock=False, include_withdrawn=False):
    query = f"SELECT {META},text FROM tasks.agent_knowledge_source WHERE {OWNER} AND id=:id"
    if not include_withdrawn:
        query += f" AND {PUBLISHED}"
    row = (await s.execute(text(query + (" FOR UPDATE" if lock else "")),
                           {"email": email, "agent": agent, "id": source_id})).mappings().first()
    if not row:
        raise MissingSource()
    return dict(row)


async def publish(s, email, agent, title, body, kind, source_id=None, version=None,
                  reply_id=None, scope="", question=""):
    body = clean(body, MAX_CHARS, "Source text")
    params = dict(email=email, agent=agent, title=clean(title, 200, "Title"), body=body,
                  kind=kind, id=source_id, scope=scope, question=question, reply_id=reply_id)
    if source_id:
        current = await source(s, email, agent, source_id, lock=True, include_withdrawn=reply_id is not None)
        if current["version"] != version:
            raise StaleSource()
        if current["kind"] != kind:
            raise ValueError("Edit this source using its original source type.")
        statement = f"""UPDATE tasks.agent_knowledge_source SET title=:title,text=:body,
            scope=:scope,question=:question,version=version+1,updated_at=now()
            WHERE {OWNER} AND id=:id"""
    else:
        statement = """INSERT INTO tasks.agent_knowledge_source
            (user_email,agent_id,title,text,kind,scope,question,reply_id)
            VALUES (:email,:agent,:title,:body,:kind,:scope,:question,:reply_id)"""
    row = dict((await s.execute(text(statement + f" RETURNING {META},text"), params)).mappings().one())
    if source_id:
        await s.execute(text("DELETE FROM tasks.agent_knowledge_passage WHERE source_id=:id"), params)
    await s.execute(text("""INSERT INTO tasks.agent_knowledge_passage(source_id,ordinal,excerpt,terms)
        VALUES (:id,:ordinal,:excerpt,
        setweight(to_tsvector('english',:header),'A') || to_tsvector('english',:excerpt))"""),
        [dict(id=row["id"], ordinal=i, excerpt=p, header=" ".join([title, scope, question]))
         for i, p in enumerate(passages(body), 1)])
    return row


async def create(s, email, agent, title, body, kind, request_key=None, file_identity=None):
    if not request_key:
        return await publish(s, email, agent, title, body, kind)
    identity = json.dumps([kind, title, file_identity or body], ensure_ascii=False)
    digest = hashlib.sha256(identity.encode()).hexdigest()
    params = dict(email=email, agent=agent, key=request_key, digest=digest)
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    {"key": f"knowledge/create/{email}/{agent}/{request_key}"})
    prior = (await s.execute(text(f"""SELECT source_id,digest FROM tasks.agent_knowledge_request
        WHERE {OWNER} AND request_key=:key"""), params)).mappings().first()
    if prior:
        if prior["digest"] != digest:
            raise RequestConflict("This draft was already submitted with different content.")
        try:
            return await source(s, email, agent, prior["source_id"])
        except MissingSource as exc:
            raise RequestConflict("The previously submitted source was deleted.") from exc
    result = await publish(s, email, agent, title, body, kind)
    await s.execute(text("""INSERT INTO tasks.agent_knowledge_request
        (user_email,agent_id,request_key,digest,source_id) VALUES (:email,:agent,:key,:digest,:id)"""),
        dict(params, id=result["id"]))
    return result


async def remove(s, email, agent, source_id, version):
    current = await source(s, email, agent, source_id, lock=True)
    if current["version"] != version:
        raise StaleSource()
    params = {"email": email, "agent": agent, "id": source_id}
    if current["kind"] == "correction":
        await s.execute(text(f"""UPDATE tasks.agent_knowledge_source
            SET text='',title='',scope='',question='',version=version+1,updated_at=now()
            WHERE {OWNER} AND id=:id"""), params)
        await s.execute(text("DELETE FROM tasks.agent_knowledge_passage WHERE source_id=:id"), params)
    else:
        await s.execute(text(f"DELETE FROM tasks.agent_knowledge_source WHERE {OWNER} AND id=:id"), params)


async def _correction_row(s, email, agent_id, reply_id, lock=False):
    query = f"SELECT {META},text FROM tasks.agent_knowledge_source WHERE {OWNER} AND reply_id=:reply"
    row = (await s.execute(text(query + (" FOR UPDATE" if lock else "")),
        {"email": email, "agent": agent_id, "reply": str(reply_id)})).mappings().first()
    return dict(row) if row else None


async def get_correction(s, email, agent_id, reply_id):
    row = await _correction_row(s, email, agent_id, reply_id)
    return row if row and row["text"] else None


async def correction_version(s, email, agent_id, reply_id):
    row = await _correction_row(s, email, agent_id, reply_id)
    return row["version"] if row else 0


async def set_correction(s, email, agent_id, reply_id, question, scope, correction,
                         expected_version=None):
    # A new correction has no row to lock. Hold a transaction lock for this reply
    # through the rating and passage writes in the caller's transaction.
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    {"key": f"knowledge/{email}/{agent_id}/{reply_id}"})
    prior = await _correction_row(s, email, agent_id, reply_id, lock=True)
    version = prior["version"] if prior else 0
    if expected_version is not None and expected_version != version:
        raise StaleSource()
    if not correction.strip():
        if prior and prior["text"]:
            await remove(s, email, agent_id, prior["id"], version)
        return None
    scope = clean(scope or question[:200], 500, "Correction scope")
    if prior and prior["scope"] == scope and prior["text"] == correction.strip():
        return prior
    return await publish(s, email, agent_id, scope[:200], correction, "correction",
                         prior["id"] if prior else None, version, str(reply_id), scope, question)


def _terms(question):
    # websearch_to_tsquery handles stemming, stop words and safe lexical OR.
    words = re.findall(r"\w+", question[:1600].lower())[:72]
    # The English stemmer handles inflections but treats "mile" and "mileage"
    # as distinct lexemes. Expand common workplace terms at query time.
    for synonyms in (("mile", "miles", "mileage"), ("vacation", "pto", "holiday"),
                     ("receipt", "receipts", "proof"), ("reimburse", "reimbursement", "repayment")):
        if any(word in words for word in synonyms):
            words.extend(synonyms)
    return " OR ".join(dict.fromkeys(words))


async def search(email, agent_id, question, recent_subject=""):
    async with session() as s:
        rows = await s.execute(text("""
            WITH query AS (SELECT websearch_to_tsquery('english',:q) AS q,
                                  websearch_to_tsquery('english',:subject) AS recent),
            hits AS (
                SELECT s.id::text AS id,s.version,s.title,s.scope,s.question,s.kind,
                       s.updated_at,p.ordinal,p.excerpt,
                       s.kind='correction' AND (to_tsvector('english',s.scope) @@ q
                           OR to_tsvector('english',s.scope) @@ recent) AS scoped_correction,
                       ts_rank(p.terms,q)*3 + ts_rank(p.terms,recent) AS relevance
                FROM tasks.agent_knowledge_source s JOIN tasks.agent_knowledge_passage p
                  ON p.source_id=s.id CROSS JOIN query
                WHERE s.user_email=:email AND s.agent_id=:agent
                  AND (p.terms @@ q OR p.terms @@ recent)
            ), ranked AS (
                SELECT *,row_number() OVER (PARTITION BY id ORDER BY relevance DESC,ordinal) AS n
                FROM hits
            ), candidates AS (
                SELECT *,row_number() OVER (PARTITION BY scoped_correction
                    ORDER BY n,relevance DESC,updated_at DESC,id,ordinal) AS position
                FROM ranked WHERE n<=3
            )
            SELECT id,version,title,scope,question,kind,updated_at,'Passage ' || ordinal AS location,excerpt
            FROM candidates ORDER BY (scoped_correction AND position<=2) DESC,
                                     relevance DESC,updated_at DESC,id,ordinal LIMIT 10
        """), dict(email=email.strip().lower(), agent=agent_id, q=_terms(question), subject=_terms(recent_subject)))
        return [dict(row) for row in rows.mappings()]
