"""Build the CURA-X knowledge base in ChromaDB.

  python ingest.py --medlineplus              # download + index all English MedlinePlus health topics
  python ingest.py --medlineplus-file x.xml   # index a MedlinePlus XML file you downloaded yourself
  python ingest.py --dir data/extra           # index your own .txt / .md / .pdf files (e.g. WHO, ICMR guidelines)
  python ingest.py --stats                    # show how many passages are indexed
"""
import argparse
import hashlib
import html
import os
import re
import urllib.request
import xml.etree.ElementTree as ET

from cura.config import Settings
from cura.retrieval import KnowledgeBase, SentenceTransformerEmbedder

MEDLINEPLUS_INDEX = "https://medlineplus.gov/xml.html"


def chunk_text(text: str, size: int = 900, overlap: int = 150) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= size:
        return [text] if text else []
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):  # prefer to cut at a sentence end
            cut = text.rfind(". ", start + size // 2, end)
            if cut != -1:
                end = cut + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def strip_html(s: str) -> str:
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", ". ", s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"\.\s*\.", ".", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_medlineplus(path: str) -> list[dict]:
    """Return one record per English health topic: title, url, summary text."""
    records = []
    for _, el in ET.iterparse(path, events=("end",)):
        if el.tag != "health-topic":
            continue
        if el.get("language", "English") == "English":
            summary = strip_html(el.findtext("full-summary") or "")
            also = [a.text for a in el.findall("also-called") if a.text]
            if summary:
                text = summary if not also else f"{el.get('title')} (also called {', '.join(also)}). {summary}"
                records.append({"title": el.get("title", "Untitled"), "url": el.get("url", ""), "text": text})
        el.clear()
    return records


def download_medlineplus(dest_dir: str) -> str:
    page = urllib.request.urlopen(MEDLINEPLUS_INDEX, timeout=60).read().decode("utf-8", "ignore")
    links = re.findall(r"https://medlineplus\.gov/xml/mplus_topics_\d{4}-\d{2}-\d{2}\.xml", page)
    if not links:
        raise SystemExit("Could not find the MedlinePlus XML link. Download it manually from "
                         f"{MEDLINEPLUS_INDEX} and use --medlineplus-file.")
    url = sorted(set(links))[-1]
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, os.path.basename(url))
    if not os.path.exists(path):
        print(f"Downloading {url} ...")
        urllib.request.urlretrieve(url, path)
    return path


def read_dir(folder: str) -> list[dict]:
    records = []
    for root, _, files in os.walk(folder):
        for name in sorted(files):
            path = os.path.join(root, name)
            ext = name.lower().rsplit(".", 1)[-1]
            if ext in ("txt", "md"):
                text = open(path, encoding="utf-8", errors="ignore").read()
            elif ext == "pdf":
                from pypdf import PdfReader
                text = " ".join((p.extract_text() or "") for p in PdfReader(path).pages)
            else:
                continue
            title = os.path.splitext(name)[0].replace("_", " ").replace("-", " ")
            records.append({"title": title, "url": "", "text": text, "publisher": "Local guideline document"})
    return records


def index(kb: KnowledgeBase, records: list[dict], publisher: str) -> int:
    ids, texts, metas = [], [], []
    for r in records:
        for i, chunk in enumerate(chunk_text(r["text"])):
            key = f"{r['title']}|{r.get('url','')}|{i}"
            ids.append(hashlib.sha1(key.encode()).hexdigest())
            texts.append(chunk)
            metas.append({"title": r["title"], "url": r.get("url", ""), "publisher": r.get("publisher", publisher)})
    kb.add(ids, texts, metas)
    return len(ids)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--medlineplus", action="store_true")
    ap.add_argument("--medlineplus-file")
    ap.add_argument("--dir")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()

    s = Settings()
    kb = KnowledgeBase(s.chroma_dir, s.collection, SentenceTransformerEmbedder(s.embed_model))
    if a.medlineplus or a.medlineplus_file:
        path = a.medlineplus_file or download_medlineplus("./data/raw")
        recs = parse_medlineplus(path)
        print(f"MedlinePlus: {len(recs)} topics -> {index(kb, recs, 'MedlinePlus (NIH)')} passages")
    if a.dir:
        recs = read_dir(a.dir)
        print(f"{a.dir}: {len(recs)} files -> {index(kb, recs, 'Local guideline document')} passages")
    print(f"Knowledge base now holds {kb.count()} passages.")


if __name__ == "__main__":
    main()
