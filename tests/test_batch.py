import zipfile

from amcr_import_validation.batch import batch_idents, round_dir, zip_batch


def make_batch(tmp_path, files: dict[str, bytes]):
    rd = round_dir(tmp_path, 1)
    rd.batch_dir.mkdir(parents=True)
    for name, content in files.items():
        (rd.batch_dir / name).write_bytes(content)
    return rd


def test_round_dir_naming(tmp_path):
    rd = round_dir(tmp_path, 7)
    assert rd.path == tmp_path / "round-007"
    assert rd.expected_json == tmp_path / "round-007" / "expected.json"
    assert rd.live_verdict_json.name == "live_verdict.json"
    assert rd.batch_dir.name == "batch"


def test_zip_batch_flat(tmp_path):
    rd = make_batch(tmp_path, {"b.csv": b"x\n", "a.csv": b"y\n", "note.txt": b"z"})
    with zipfile.ZipFile(zip_batch(rd)) as zf:
        assert zf.namelist() == ["a.csv", "b.csv"]


def test_batch_idents_first_column(tmp_path):
    rd = make_batch(tmp_path, {"dokumenty.csv": b"ident_cely,popis\nC-DT-1,a\nC-DT-2,b\n"})
    assert batch_idents(rd) == {"dokumenty": ["C-DT-1", "C-DT-2"]}


def test_batch_idents_bad_encoding_does_not_crash(tmp_path):
    rd = make_batch(tmp_path, {"dokumenty.csv": b"ident_cely,popis\n\xff\xfeC-DT-1,\x80\n"})
    idents = batch_idents(rd)
    assert len(idents["dokumenty"]) == 1


def test_batch_idents_skips_empty(tmp_path):
    rd = make_batch(tmp_path, {"dokumenty.csv": b"ident_cely,popis\n,a\n  ,b\nC-DT-3,c\n\n"})
    assert batch_idents(rd) == {"dokumenty": ["C-DT-3"]}


def test_batch_idents_header_only_or_empty_file(tmp_path):
    rd = make_batch(tmp_path, {"a.csv": b"ident_cely\n", "b.csv": b""})
    assert batch_idents(rd) == {"a": [], "b": []}


def test_batch_idents_huge_field_does_not_crash(tmp_path):
    rd = make_batch(tmp_path, {"dokumenty.csv": b"ident_cely,popis\nC-DT-1," + b"x" * 300_000 + b"\n"})
    assert batch_idents(rd) == {"dokumenty": ["C-DT-1"]}


def test_batch_idents_unbalanced_quotes_do_not_crash(tmp_path):
    rd = make_batch(tmp_path, {"dokumenty.csv": b'ident_cely,popis\nC-DT-1,"open quote\nC-DT-2,x\n'})
    assert isinstance(batch_idents(rd)["dokumenty"], list)
