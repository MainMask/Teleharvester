"""The scrape's tables (scraper/datafiles.py): written and read back as they were."""

from datetime import datetime, timezone

import openpyxl
import pandas as pd
import pytest

from scraper.datafiles import clean_xml_text, format_duration, read_table, save_table
from scraper.errors import ScrapeError


@pytest.mark.parametrize("frame, cell, text", [
    ({"Content": ["=== NEWS ===", "ok"]}, "A2", "=== NEWS ==="),  # not a formula
    ({"=promo": [1]}, "A1", "=promo"),                            # a header neither
    ({"Content": ["#N/A"]}, "A2", "#N/A"),                        # nor an error code
], ids=["formula", "header", "error-code"])
def test_excel_keeps_text_that_looks_like_a_formula_as_text(tmp_path, frame, cell, text):
    from scraper.datafiles import save_table

    path = save_table(pd.DataFrame(frame), tmp_path / "x", "excel")
    written = openpyxl.load_workbook(path)["Sheet1"][cell]
    assert (written.value, written.data_type) == (text, "s")


def test_csv_keeps_text_that_looks_like_a_formula_as_text(tmp_path):
    df = pd.DataFrame({"Group": ["@news", "@news"], "=promo": [1, 2],
                       "Content": ['=HYPERLINK("http://x","y")', "@SUM(1+1)*cmd|' /C calc'!A0"],
                       "Name": ["-5 лучше", "Аня"]})
    back = read_table(save_table(df, tmp_path / "out", "csv"))
    assert list(back.columns) == ["Group", "'=promo", "Content", "Name"]
    assert list(back["Group"]) == ["@news", "@news"]  # a @username: as is
    assert list(back["'=promo"]) == [1, 2]  # numbers: as is
    assert list(back["Content"]) == ['\'=HYPERLINK("http://x","y")', "'@SUM(1+1)*cmd|' /C calc'!A0"]
    assert list(back["Name"]) == ["'-5 лучше", "Аня"]
    # parquet keeps the text untouched: only a CSV is opened in Excel
    assert read_table(save_table(df, tmp_path / "raw", "parquet"))["Content"][0] == '=HYPERLINK("http://x","y")'


class TestReadTableKeepsNaText:
    def test_xlsx_and_csv(self, tmp_path):
        from scraper.datafiles import read_table, save_table

        df = pd.DataFrame({"Name": ["NA", "Nan", None], "n": [1, 2, 3]})
        for fmt in ("excel", "csv"):
            out = read_table(save_table(df, tmp_path / f"t_{fmt}", fmt))
            assert list(out["Name"][:2]) == ["NA", "Nan"] and pd.isna(out["Name"][2])


def test_clean_xml_text_handles_none_and_control_chars():
    assert clean_xml_text(None) == ""
    assert clean_xml_text("a\x00b\x07c") == "abc"
    assert clean_xml_text("normal текст 😀") == "normal текст 😀"


def test_format_duration():
    assert format_duration(90061) == "01:01:01:01"


@pytest.mark.parametrize("fmt", ["parquet", "xlsx", "csv"])
def test_save_read_roundtrip(tmp_path, fmt):
    df = pd.DataFrame({"Group": ["@a", "@b"], "Content": ["hi", "yo"]})
    path = save_table(df, tmp_path / "out", fmt)
    back = read_table(path)
    assert list(back["Content"]) == ["hi", "yo"]


def test_save_table_keeps_dotted_name(tmp_path):
    df = pd.DataFrame({"a": [1]})
    out = save_table(df, tmp_path / "my.data.2024", "parquet")
    assert out.name == "my.data.2024.parquet"
    assert read_table(out)["a"].tolist() == [1]


def test_save_table_parquet_is_whole_or_not_at_all(tmp_path, monkeypatch):
    # a base (members, a rebuilt participants one) must survive a kill mid-write
    path = save_table(pd.DataFrame({"ID": [1]}), tmp_path / "base", "parquet")
    before = path.read_bytes()

    def killed(self, dest, *args, **kwargs):
        with open(dest, "wb") as fileobj:
            fileobj.write(b"half")
        raise MemoryError

    monkeypatch.setattr(pd.DataFrame, "to_parquet", killed)
    with pytest.raises(MemoryError):
        save_table(pd.DataFrame({"ID": [1, 2]}), tmp_path / "base", "parquet")
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.glob("*.parquet")) == ["base.parquet"]  # no .tmp offered


def test_save_table_excel_takes_aware_dates(tmp_path):
    # e.g. `verify --output` dates, converted with `read --to excel`
    df = pd.DataFrame({"Date": [datetime(2024, 1, 1, 10, tzinfo=timezone.utc)]})
    out = save_table(df, tmp_path / "missed", "excel")
    assert read_table(out)["Date"].tolist() == [pd.Timestamp("2024-01-01 10:00")]  # naive UTC


def test_save_table_warns_when_excel_would_truncate(tmp_path, capsys):
    save_table(pd.DataFrame({"a": ["short"]}), tmp_path / "ok", "excel")
    assert "WARNING" not in capsys.readouterr().out

    df = pd.DataFrame({"Comments List": ["x" * 40_000]})  # str dtype on pandas 3, object on 2
    with pytest.warns(UserWarning):  # openpyxl truncates the long cell to 32767 chars
        save_table(df, tmp_path / "long", "excel")
    assert "Excel truncates at 32767" in capsys.readouterr().out


def test_excel_keeps_access_hash_exact(tmp_path):
    from openpyxl import load_workbook

    df = pd.DataFrame({"ID": [1, 2],
                       "Access Hash": pd.array([-8712345678901234567, None], dtype="Int64")})
    out = save_table(df, tmp_path / "people", "excel")
    assert load_workbook(out).active["B2"].value == "-8712345678901234567"  # text, not rounded
    back = read_table(out)
    assert str(back["Access Hash"].dtype) == "Int64"
    assert back["Access Hash"][0] == -8712345678901234567
    assert pd.isna(back["Access Hash"][1])


def test_csv_keeps_access_hash_exact(tmp_path):
    df = pd.DataFrame({"ID": [1, 2],
                       "Access Hash": pd.array([-8712345678901234567, None], dtype="Int64")})
    back = read_table(save_table(df, tmp_path / "people", "csv"))
    assert str(back["Access Hash"].dtype) == "Int64"
    assert back["Access Hash"][0] == -8712345678901234567  # not rounded via float64
    assert pd.isna(back["Access Hash"][1])


def test_save_table_excel_strips_control_chars(tmp_path):
    out = save_table(pd.DataFrame({"Comment Content": ["a\x0bb", None]}), tmp_path / "x", "excel")
    assert read_table(out)["Comment Content"].tolist()[0] == "ab"


def test_save_table_creates_parent_dir(tmp_path):
    path = save_table(pd.DataFrame({"a": [1]}), tmp_path / "new" / "x", "parquet")
    assert path == tmp_path / "new" / "x.parquet" and path.exists()


def test_read_table_rejects_xls(tmp_path):
    with pytest.raises(ValueError, match="Неподдерживаемый тип файла"):
        read_table(tmp_path / "old.xls")


def test_resolve_inputs_rejects_folder_without_parquet(tmp_path):
    from scraper.datafiles import resolve_inputs

    (tmp_path / "x.xlsx").write_bytes(b"")
    with pytest.raises(ScrapeError, match="Нет .parquet-файлов"):
        resolve_inputs(str(tmp_path))
