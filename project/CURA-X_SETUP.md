# CURA-X — Running the full pipeline

## What each paper module maps to

| Paper module (Section IV) | Code |
|---|---|
| A. Multilingual input/output (EN, HI, TE, ES) | `cura/language.py` — script/langdetect identification, LLM translation in and out |
| B. Task parsing | `cura/parsing.py` — core entities, sub-questions, clinical manifestations, follow-up resolution |
| C. Emergency risk detection | `cura/emergency.py` — red-flag regex rules + LLM triage; pre-translated 112/108 and Tele-MANAS 14416 advisories |
| D. Precision retrieval | `cura/retrieval.py` — ChromaDB, one query per sub-question, merge, relevance threshold |
| E. Confidence-aware reasoning | `cura/confidence.py` — retrieval strength, coverage, self-consistency, claim support; bands ≥0.85 / ≥0.65 |
| F. Hallucination verification | `cura/verification.py` — per-claim SUPPORTED / CONTRADICTED / NOT_FOUND; contradicted removed, unsupported marked † |
| G. Explainable AI | `cura/explain.py` — evidence-only rationale, what-was-checked summary, source list |
| H. Voice | `cura/voice.py` (Whisper STT) + browser text-to-speech in `Chatbot.tsx` |
| Algorithm 1 | `cura/pipeline.py` |

## 1. Install

```bash
cd project
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
npm install
cp env.example .env        # then put your GROQ_API_KEY and JWT_SECRET in .env
```

## 2. Build the knowledge base (once, ~10–20 min on a laptop CPU)

```bash
python ingest.py --medlineplus          # ~1,000 MedlinePlus health topics
python ingest.py --dir data/extra       # optional: drop WHO / ICMR guideline PDFs or .txt files here
python ingest.py --stats
```
The first run downloads the embedding model (~90 MB) from Hugging Face.

## 3. Run (three terminals)

```bash
python inference_server.py     # AI pipeline on :8000  — check http://localhost:8000/health
npm run server                 # Node gateway on :5000 (needs MongoDB running)
npm run dev                    # frontend on :5173
```

## 4. Tests

```bash
python -m pytest -q
```
The tests use a scripted fake model and a local embedder, so they need no API key. They check every
path: normal answer, Hindi/Telugu translation, rule- and LLM-detected emergencies, self-harm routing,
small talk, empty knowledge base, memory on/off, verification edits, and confidence bands.

## Notes

- Each medical answer makes about 7 Groq calls (most on the fast 8B model). On Groq's free tier that is
  roughly 4–5 questions per minute; set `CONSISTENCY_SAMPLES=1` to reduce it.
- Confidence uses fixed weights until `data/calibration.json` exists; the evaluation step fits it.
- Voice input uses the browser microphone (allow access when asked). Read-aloud uses the voices installed
  on the device; Telugu voices may be missing on some systems.
- Every response includes a `debug` block (stage timings, parsed query, confidence features) for evaluation.
