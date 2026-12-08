from ingest import chunk_text, parse_medlineplus

SAMPLE = """<?xml version="1.0"?><health-topics>
<health-topic title="Fever" url="https://medlineplus.gov/fever.html" language="English">
<also-called>Pyrexia</also-called>
<full-summary>&lt;p&gt;A fever is a body temperature that is higher than normal.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Rest&lt;/li&gt;&lt;/ul&gt;</full-summary>
</health-topic>
<health-topic title="Fiebre" url="https://medlineplus.gov/spanish/fever.html" language="Spanish">
<full-summary>&lt;p&gt;La fiebre...&lt;/p&gt;</full-summary></health-topic>
</health-topics>"""


def test_parse_medlineplus(tmp_path):
    p = tmp_path / "m.xml"
    p.write_text(SAMPLE, encoding="utf-8")
    recs = parse_medlineplus(str(p))
    assert len(recs) == 1 and recs[0]["title"] == "Fever"
    assert "Pyrexia" in recs[0]["text"] and "<p>" not in recs[0]["text"] and "higher than normal" in recs[0]["text"]


def test_chunking_overlaps_and_covers_text():
    text = " ".join(f"Sentence number {i} is here." for i in range(200))
    chunks = chunk_text(text, size=300, overlap=50)
    assert len(chunks) > 5 and all(len(c) <= 300 for c in chunks)
    assert "Sentence number 199" in chunks[-1]
