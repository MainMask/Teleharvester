"""The analysis tools on a scrape's files (scraper/analysis.py, modules/analysis_tools.py) and their menu in the bot
(bot/routers/scraping/analysis.py): combine, explode, participants, links, filter, sample, summary, preview."""

import asyncio
import html
import json
from datetime import datetime, timezone
from types import SimpleNamespace as ns

import pandas as pd
import pytest

from bot.callbacks import ChoiceCB, NavCB
from bot.services.jobs import JobManager
from modules.registry import COLLECT
from scraper.analysis import (
    _TME_BASE_RE,
    _TME_RE,
    _count_comments,
    _sibling_reactors,
    combine,
    explode_comments,
    filter_keywords,
    links,
    participants,
    sample,
)
from scraper.datafiles import read_table, save_table
from scraper.errors import ScrapeError

from fakes import Callback, Message, State, button_texts


def test_count_comments_from_json_string():
    payload = '[{"Type": "comment"}, {"Type": "comment"}, {"Type": "text"}]'
    assert _count_comments(payload) == 2
    assert _count_comments(None) == 0


def test_combine_tolerates_truncated_comments_list(tmp_path):
    # an Excel-truncated cell (32k limit) survives a later `read --to parquet`
    pd.DataFrame({"Group": ["@a", "@a"], "Message ID": [1, 2], "Date": ["2024-01-01", "2024-01-02"],
                  "Comments List": ['[{"Type": "comment"}]', '[{"Type": "comm']}
                 ).to_parquet(tmp_path / "p.parquet")
    out = tmp_path / "u.parquet"
    combine(str(tmp_path / "p.parquet"), str(out), ["Group", "Message ID"])
    assert pd.read_parquet(out).set_index("Message ID")["Comments"].to_dict() == {"1": 1, "2": 0}


def test_combine_errors_on_empty_inputs(tmp_path):
    pd.DataFrame().to_parquet(tmp_path / "empty.parquet")
    with pytest.raises(ScrapeError):
        combine(str(tmp_path / "*.parquet"), str(tmp_path / "out.parquet"), ["Group", "Message ID"])


def test_combine_folder_skips_non_post_files(tmp_path, capsys):
    # scrape and verify leave these next to the posts in output/
    pd.DataFrame([{"Group": "@a", "Message ID": "5", "Date": "2024-01-05 00:00:00",
                   "Comments List": "[]"}]).to_parquet(tmp_path / "T_posts.parquet")
    pd.DataFrame([{"Group": "@a", "Message ID": 77, "Reactor ID": 8,
                   "Date": "2024-01-05 01:00:00"}]).to_parquet(tmp_path / "T_reactors.parquet")
    pd.DataFrame([{"ID": 8, "Total": 1}]).to_parquet(tmp_path / "T_participants.parquet")
    pd.DataFrame([{"Message ID": 6, "Date": datetime(2024, 1, 6, tzinfo=timezone.utc)}]
                 ).to_parquet(tmp_path / "T_missed.parquet")
    out = tmp_path / "out" / "u.parquet"
    combine(str(tmp_path), str(out), ["Group", "Message ID"])
    assert read_table(out)["Message ID"].tolist() == ["5"]
    assert capsys.readouterr().out.count("not a posts file") == 3


def test_combine_only_non_post_files_says_so(tmp_path):
    pd.DataFrame([{"ID": 8, "Total": 1}]).to_parquet(tmp_path / "T_participants.parquet")
    with pytest.raises(ScrapeError, match="Не найдено непустых файлов постов"):
        combine(str(tmp_path / "T_participants.parquet"), str(tmp_path / "u.parquet"),
                ["Group", "Message ID"])


def _posts_with_comments(tmp_path, name="posts.parquet"):
    comment = {
        "Type": "comment", "Comment Author ID": 5, "Comment Author Username": "bob",
        "Comment Author Access Hash": -8712345678901234567,
        "Comment Author Name": "Bob B", "Comment Content": "hi",
        "Comment Date": "2025-01-01 00:00:00", "Comment Message ID": 100,
        "Comment Author": None, "Comment Views": None, "Comment Reactions": "",
        "Comment Shares": 0, "Comment Media": False,
        "Comment Url": "https://t.me/c/1/10?comment=100",
    }
    anon = {"Type": "comment", "Comment Author ID": None,
            "Comment Author Username": "[anonymous]", "Comment Author Name": ""}
    df = pd.DataFrame({
        "Group": ["@c1", "@c1"],
        "Message ID": [10, 11],
        "Url": ["https://t.me/c/1/10", "https://t.me/c/1/11"],
        "Comments List": [json.dumps([comment, anon]), "[]"],
    })
    src = tmp_path / name
    df.to_parquet(src)
    return src


def test_explode_comments(tmp_path):
    out = tmp_path / "comments.parquet"
    explode_comments(str(_posts_with_comments(tmp_path)), str(out))
    r = read_table(out)
    assert len(r) == 2
    assert "Comment Author Name" in r.columns
    row = r[r["Comment Author ID"] == 5].iloc[0]
    assert row["Comment Author Username"] == "bob"
    assert row["Comment Author Name"] == "Bob B"
    assert row["Comment Author Access Hash"] == -8712345678901234567  # exact int64
    assert pd.isna(r[r["Comment Author ID"].isna()].iloc[0]["Comment Author Access Hash"])
    assert row["Post ID"] == 10
    assert row["Post Url"] == "https://t.me/c/1/10"


def test_explode_comments_too_many_for_excel_goes_to_parquet(tmp_path, monkeypatch, capsys):
    from scraper import analysis

    monkeypatch.setattr(analysis, "_EXCEL_MAX_ROWS", 1)  # the fixture has 2 comments
    path = explode_comments(str(_posts_with_comments(tmp_path)), str(tmp_path / "comments"), "excel")
    assert path.suffix == ".parquet" and len(read_table(path)) == 2
    assert "exceed Excel" in capsys.readouterr().out


def test_explode_comments_too_many_for_an_xlsx_path_goes_to_parquet(tmp_path, monkeypatch):
    from scraper import analysis

    monkeypatch.setattr(analysis, "_EXCEL_MAX_ROWS", 1)
    path = explode_comments(str(_posts_with_comments(tmp_path)), str(tmp_path / "comments.xlsx"))
    assert path == tmp_path / "comments.parquet" and len(read_table(path)) == 2


def test_explode_comments_errors_when_empty(tmp_path):
    pd.DataFrame({"Group": ["@c1"], "Message ID": [10], "Comments List": ["[]"]}).to_parquet(
        tmp_path / "posts.parquet"
    )
    with pytest.raises(ScrapeError):
        explode_comments(str(tmp_path / "posts.parquet"), str(tmp_path / "out.parquet"))


def test_participants_merges_commenters_and_reactors(tmp_path):
    src = _posts_with_comments(tmp_path, "x_posts.parquet")
    pd.DataFrame({
        "Reactor ID": [5, 5, 9, 12, -1001490082514],
        "Reactor Username": ["", "", "ann", "nohash", "[channel]"],
        "Reactor Access Hash": pd.array([None, None, 42, None, None], dtype="Int64"),
        "Reactor Name": ["Bob B", "Bob B", "Ann A", "No Hash", "Some Chan"],
        "Reaction": ["👍", "🔥", "👍", "👍", "❤"],
    }).to_parquet(tmp_path / "x_reactors.parquet")
    (tmp_path / "other_reactors.parquet").write_bytes(b"unrelated")  # must NOT be picked up

    out = tmp_path / "people.parquet"
    participants(str(src), str(out))
    p = read_table(out).set_index("ID")

    # anonymous comment (ID None), channel (negative ID) and user 12 (no access hash) dropped
    assert set(p.index) == {5, 9}
    assert list(read_table(out).columns) == ["ID", "Username", "Access Hash", "Name", "Comments", "Reactions",
                                             "Messages", "Total", "Last Active", "Group", "Premium"]
    assert p.loc[5, "Access Hash"] == -8712345678901234567  # exact int64, from the comment
    assert p.loc[9, "Access Hash"] == 42
    assert (p.loc[5, "Comments"], p.loc[5, "Reactions"], p.loc[5, "Total"]) == (1, 2, 3)
    assert p.loc[5, "Username"] == "bob"          # from the comment
    assert p.loc[5, "Name"] == "Bob B"
    assert (p.loc[9, "Comments"], p.loc[9, "Reactions"]) == (0, 1)
    assert p.loc[9, "Name"] == "Ann A"


def test_sibling_reactors_matches_dated_names(tmp_path):
    span = "_01.05.2022-24.07.2026"
    (tmp_path / f"Baza_reactors{span}.parquet").write_bytes(b"x")
    posts = tmp_path / f"Baza_posts{span}.parquet"
    posts.write_bytes(b"x")
    assert _sibling_reactors(str(posts)) == [tmp_path / f"Baza_reactors{span}.parquet"]

    # undated (pre-feature) layout still resolves
    (tmp_path / "Old_reactors.parquet").write_bytes(b"x")
    assert _sibling_reactors(str(tmp_path / "Old_posts.parquet")) == [tmp_path / "Old_reactors.parquet"]


def test_participants_errors_when_nobody(tmp_path):
    pd.DataFrame({"Comments List": ["[]"]}).to_parquet(tmp_path / "posts.parquet")
    with pytest.raises(ScrapeError):
        participants(str(tmp_path / "posts.parquet"), str(tmp_path / "out.parquet"))


def test_participants_leaves_out_the_scraping_account(tmp_path):
    src = _posts_with_comments(tmp_path, "x_posts.parquet")
    pd.DataFrame({"Reactor ID": [9], "Reactor Username": ["ann"],
                  "Reactor Access Hash": pd.array([42], dtype="Int64")}).to_parquet(tmp_path / "x_reactors.parquet")
    out = participants(str(src), str(tmp_path / "people"), owner_id=5)  # the owner commented itself
    p = read_table(out)
    assert list(p["ID"]) == [9] and list(p["Owner ID"]) == [5]


def test_participants_writes_no_empty_base(tmp_path):
    # the only commenter is the scraping account: nobody is left to mail
    with pytest.raises(ScrapeError, match="access hash"):
        participants(str(_posts_with_comments(tmp_path)), str(tmp_path / "people"), owner_id=5)
    assert not list(tmp_path.glob("people*"))


def test_combine_custom_dedup_cols_without_message_id(tmp_path):
    pd.DataFrame(
        {"Url": ["a", "b", "a"], "Date": ["2024-01-01", "2024-01-02", "2024-01-01"],
         "Comments List": [None, None, None]}
    ).to_parquet(tmp_path / "f.parquet")
    out = tmp_path / "out.parquet"
    combine(str(tmp_path / "*.parquet"), str(out), ["Url"])
    assert len(read_table(out)) == 2


def test_tme_link_extraction_and_normalisation():
    text = "join https://t.me/foo/123 and https://t.me/bar?x=1"
    links = _TME_RE.findall(text)
    assert len(links) == 2
    assert _TME_BASE_RE.match(links[0]).group(1) == "foo"


def test_links_keep_channel_for_web_private_and_invite_links(tmp_path):
    text = ("https://t.me/s/durov https://t.me/durov/5 https://t.me/boost/durov "
            "https://t.me/c/123/5 https://t.me/joinchat/AbC https://t.me/addlist/XyZ "
            "https://t.me/foo/123 https://t.me/share/url?url=x https://t.me/addstickers/Pack "
            "https://t.me/iv?url=x https://t.me/boost t.me/foo abct.me/nope "
            "t.me/DUROV https://t.me/+AbCd https://t.me/+abcd https://t.me/+AbC")
    pd.DataFrame({"Content": [text]}).to_parquet(tmp_path / "in.parquet")
    links(str(tmp_path / "in.parquet"), str(tmp_path / "l"))
    counts = dict(read_table(tmp_path / "l.xlsx").values)
    assert counts == {"https://t.me/durov": 4, "https://t.me/+AbCd": 1, "https://t.me/+abcd": 1,
                      "https://t.me/c/123": 1,
                      "https://t.me/+AbC": 2,  # joinchat/AbC is the same invite
                      "https://t.me/addlist/XyZ": 1,
                      "https://t.me/foo": 2}


@pytest.mark.parametrize("text, expected", [
    # invite hashes are base64url: '-' is part of the hash, not the end of the link
    pytest.param("https://t.me/+Zb-8yXhQ3WJkNWU6 https://t.me/+Zb-other "
                 "t.me/joinchat/AAAAAE-abc_d t.me/addlist/ab-CD",
                 {"https://t.me/+Zb-8yXhQ3WJkNWU6": 1, "https://t.me/+Zb-other": 1, "https://t.me/+AAAAAE-abc_d": 1,
                  "https://t.me/addlist/ab-CD": 1}, id="dashes_in_invite_hashes"),
    # the domain ignores case, the invite hash keeps it
    pytest.param("telegram.me/Foo https://www.t.me/foo t.me/foo Telegram.me/foo HTTPS://T.ME/foo "
                 "https://telegram.dog/joinchat/AbC T.me/+XyZ sometelegram.me/x",
                 {"https://t.me/foo": 5, "https://t.me/+AbC": 1, "https://t.me/+XyZ": 1},
                 id="telegram_me_and_www_aliases"),
])
def test_links_are_counted_as_one_form(tmp_path, text, expected):
    pd.DataFrame({"Content": [text]}).to_parquet(tmp_path / "in.parquet")
    links(str(tmp_path / "in.parquet"), str(tmp_path / "l"))
    assert dict(read_table(tmp_path / "l.xlsx").values) == expected


@pytest.mark.parametrize("n_matches, files", [(3, ["f_unique.xlsx"]),
                                              (4, ["f_part_1.xlsx", "f_part_2.xlsx"])])
def test_filter_file_split(tmp_path, n_matches, files):
    pd.DataFrame({"Content": ["foo"] * n_matches}).to_parquet(tmp_path / "in.parquet")
    filter_keywords(str(tmp_path / "in.parquet"), str(tmp_path / "f"), "Content", ["foo"], 3)
    assert sorted(p.name for p in tmp_path.glob("f_*.xlsx")) == files


@pytest.mark.parametrize("content, keywords", [
    pytest.param("foo bar", ["foo", "foo"], id="same"),
    # the match ignores case, so «Крипта» and «крипта» are one keyword (the first spelling kept)
    pytest.param("крипта растёт", ["Крипта", "крипта"], id="another_case"),
])
def test_filter_repeated_keyword_counts_once(tmp_path, content, keywords):
    pd.DataFrame({"Content": [content]}).to_parquet(tmp_path / "in.parquet")
    filter_keywords(str(tmp_path / "in.parquet"), str(tmp_path / "f"), "Content", keywords, 10)
    out = pd.read_excel(tmp_path / "f_unique.xlsx")
    assert list(out.columns) == ["Content", keywords[0], "Keyword_Count"]
    assert out["Keyword_Count"].tolist() == [1]


@pytest.mark.parametrize("name, made", [
    pytest.param("kw_01.01.2024", "kw_01.01.2024_unique.xlsx", id="dotted_name_kept"),
    pytest.param("kw.parquet", "kw_unique.xlsx", id="data_extension_dropped"),
])
def test_filter_output_name(tmp_path, name, made):
    pd.DataFrame({"Content": ["foo"]}).to_parquet(tmp_path / "in.parquet")
    filter_keywords(str(tmp_path / "in.parquet"), str(tmp_path / name), "Content", ["foo"], 10)
    assert (tmp_path / made).exists()


def test_sample_larger_than_data_returns_all_rows(tmp_path, capsys):
    # URL-only texts pass the length filter but are empty once URLs are stripped
    texts = ([f"long enough text number {i} here" for i in range(46)]
             + [f"https://example.com/some/long/url/{i}" for i in range(4)])
    pd.DataFrame({"id": range(50), "Content": texts, "Group": ["@a"] * 30 + ["@b"] * 20}
                 ).to_parquet(tmp_path / "in.parquet")
    sample(str(tmp_path / "in.parquet"), str(tmp_path / "s"), "Content", "Group", 10_000, 20)
    out = read_table(tmp_path / "s.xlsx")
    assert sorted(out["id"]) == list(range(50))  # every source row exactly once
    assert f"Saved: {tmp_path / 's.xlsx'} (50 rows)" in capsys.readouterr().out


def test_sample_nothing_left_after_min_length(tmp_path):
    pd.DataFrame({"Content": ["short"], "Group": ["@a"]}).to_parquet(tmp_path / "in.parquet")
    with pytest.raises(ScrapeError, match="длиннее"):
        sample(str(tmp_path / "in.parquet"), str(tmp_path / "s"), "Content", "Group", 10, 20)


def test_participants_skips_excel_truncated_comments_list(tmp_path, capsys):
    long_thread = json.dumps([{"Type": "comment", "Comment Author ID": i,
                               "Comment Content": "Привет мир " * 30} for i in range(120)])
    ok_thread = json.dumps([{"Type": "comment", "Comment Author ID": 5,
                             "Comment Author Username": "bob", "Comment Author Access Hash": 1}])
    df = pd.DataFrame({"Group": ["@a", "@a"], "Message ID": [1, 2],
                       "Comments List": [long_thread, ok_thread]})
    with pytest.warns(UserWarning):  # openpyxl truncates the long cell to 32767 chars
        src = save_table(df, tmp_path / "x_posts", "excel")

    participants(str(src), str(tmp_path / "people.parquet"), reactors="")
    assert list(read_table(tmp_path / "people.parquet")["ID"]) == [5]
    assert "@a/1: Comments List is not valid JSON" in capsys.readouterr().out


def test_sample_and_filter_keep_excel_truncated_comments_list(tmp_path):
    long_thread = json.dumps([{"Type": "comment", "Comment Content": "Привет мир " * 30}] * 120)
    df = pd.DataFrame({"Group": ["@a"], "Content": ["some long enough content here"],
                       "Comments List": [long_thread]})
    with pytest.warns(UserWarning):  # openpyxl truncates the long cell to 32767 chars
        src = str(save_table(df, tmp_path / "x_posts", "excel"))

    sample(src, str(tmp_path / "s"), "Content", "Group", 10, 5)
    filter_keywords(src, str(tmp_path / "f"), "Content", ["some"], 100)
    assert len(read_table(tmp_path / "s.xlsx")) == len(read_table(tmp_path / "f_unique.xlsx")) == 1


def test_filter_rejects_keyword_matching_a_column(tmp_path):
    pd.DataFrame({"Content": ["about Media"], "Media": [True]}).to_parquet(tmp_path / "in.parquet")
    with pytest.raises(ScrapeError, match="Media"):
        filter_keywords(str(tmp_path / "in.parquet"), str(tmp_path / "f"), "Content", ["Media"], 10)


def test_sample_keeps_rows_with_empty_category(tmp_path):
    texts = [f"long enough text number {i} here" for i in range(6)]
    pd.DataFrame({"id": range(6), "Content": texts, "Group": ["@a", None, "@b", None, "@a", "@b"]}
                 ).to_parquet(tmp_path / "in.parquet")
    sample(str(tmp_path / "in.parquet"), str(tmp_path / "s"), "Content", "Group", 10_000, 20)
    assert sorted(read_table(tmp_path / "s.xlsx")["id"]) == list(range(6))


def test_filter_keeps_comments_list_as_readable_json(tmp_path):
    # an older file: Cyrillic escaped as \uXXXX by json.dumps' default ensure_ascii
    comments = json.dumps([{"Type": "comment", "Comment Author ID": 5,
                            "Comment Author Access Hash": 1, "Comment Content": "привет"}])
    pd.DataFrame({"Group": ["@a"], "Message ID": ["1"], "Content": ["foo"],
                  "Comments List": [comments]}).to_parquet(tmp_path / "in.parquet")
    filter_keywords(str(tmp_path / "in.parquet"), str(tmp_path / "f"), "Content", ["foo"], 10)

    cell = pd.read_excel(tmp_path / "f_unique.xlsx")["Comments List"][0]
    assert "привет" in cell and json.loads(cell)[0]["Comment Content"] == "привет"
    participants(str(tmp_path / "f_unique.xlsx"), str(tmp_path / "p.parquet"), reactors="")
    assert list(read_table(tmp_path / "p.parquet")["ID"]) == [5]  # usable by the next command


def test_links_and_filter_handle_empty_content_after_xlsx(tmp_path):
    # a media-only post has Content "" -> the xlsx cell reads back as NaN
    df = pd.DataFrame({"Group": ["@a", "@a"], "Message ID": ["2", "1"],
                       "Content": ["see t.me/foo", ""]})
    src = str(save_table(df, tmp_path / "posts", "excel"))

    links(src, str(tmp_path / "l"))
    assert pd.read_excel(tmp_path / "l.xlsx").to_dict("records") == [
        {"Telegram Link": "https://t.me/foo", "Frequency": 1}]
    filter_keywords(src, str(tmp_path / "f"), "Content", ["foo"], 10)
    assert len(pd.read_excel(tmp_path / "f_unique.xlsx")) == 1


def test_participants_reads_no_post_text_and_counts_per_person(tmp_path, monkeypatch):
    import json

    from scraper import analysis

    src = tmp_path / "x_posts.parquet"
    comment = {"Type": "comment", "Comment Author ID": 7, "Comment Author Username": "bob",
               "Comment Author Access Hash": 2**60 + 7, "Comment Author Name": "Bob"}
    pd.DataFrame({"Group": ["@g", "@g"], "Message ID": ["1", "2"], "Content": ["long text"] * 2,
                  "Comments List": [json.dumps([comment, comment]), json.dumps([comment])],
                  "Author ID": [7, -100], "Author Username": ["", "[channel]"],
                  "Author Access Hash": pd.array([2**60 + 7, None], dtype="Int64"),
                  "Author Name": ["Bob", "Chan"]}).to_parquet(src)
    read = []
    real = analysis.pq.ParquetFile.iter_batches

    def spy(self, batch_size=65536, columns=None, **kw):
        read.append((batch_size, columns))
        return real(self, batch_size=batch_size, columns=columns, **kw)

    monkeypatch.setattr(analysis.pq.ParquetFile, "iter_batches", spy)

    p = read_table(participants(str(src), str(tmp_path / "people.parquet"), reactors="")).set_index("ID")
    [(batch_size, columns)] = read
    assert "Content" not in columns and batch_size == analysis.POSTS_BATCH_ROWS  # in batches, never the text
    assert (p.loc[7, "Comments"], p.loc[7, "Messages"], p.loc[7, "Total"]) == (3, 1, 4)
    assert p.loc[7, "Access Hash"] == 2**60 + 7 and p.loc[7, "Username"] == "bob"
    assert list(p.index) == [7]  # the channel's own post is no one


def test_participants_keep_when_and_where_each_was_last_active_the_freshest_first(tmp_path):
    import json

    src = tmp_path / "x_posts.parquet"

    def comment(pid, at):
        return {"Type": "comment", "Comment Author ID": pid, "Comment Author Username": f"u{pid}",
                "Comment Author Access Hash": pid * 10, "Comment Author Name": "", "Comment Date": at}

    pd.DataFrame({"Group": ["@old", "@new"], "Message ID": [1, 2],
                  "Comments List": [json.dumps([comment(7, "2026-01-01 10:00:00"), comment(8, "2026-03-01 10:00:00")]),
                                    json.dumps([comment(7, "2026-05-01 09:00:00")])],
                  "Author ID": [9, -100], "Author Username": ["u9", "[channel]"],
                  "Author Access Hash": pd.array([90, None], dtype="Int64"), "Author Name": ["", ""],
                  "Date": pd.to_datetime(["2026-04-01 12:00:00", "2026-05-02 00:00:00"])}).to_parquet(src)
    pd.DataFrame({"Reactor ID": [8, 11], "Reactor Username": ["u8", "u11"],
                  "Reactor Access Hash": pd.array([80, 110], dtype="Int64"), "Reactor Name": ["", ""],
                  "Date": ["2026-04-15 08:00:00", ""], "Group": ["@react", "@react"]}).to_parquet(
        tmp_path / "x_reactors.parquet")

    p = read_table(participants(str(src), str(tmp_path / "people.parquet")))
    # 7: its newest comment, under @new; 8: a reaction newer than its comment; 9: its own message in the group;
    # 11: a reaction with no date — last
    assert list(p["ID"]) == [7, 8, 9, 11]
    assert list(p["Last Active"][:3]) == ["2026-05-01 09:00:00", "2026-04-15 08:00:00", "2026-04-01 12:00:00"]
    assert list(p["Group"][:3]) == ["@new", "@react", "@old"] and pd.isna(p["Last Active"][3])


def test_participants_are_premium_if_seen_with_it_anywhere(tmp_path):
    """Premium from a message, a comment or a reaction (the mailing writes to them first); a file scraped before it
    was kept has none: not Premium."""
    import json

    src = tmp_path / "x_posts.parquet"

    def comment(pid, premium=None):
        return {"Type": "comment", "Comment Author ID": pid, "Comment Author Username": f"u{pid}",
                "Comment Author Access Hash": pid * 10, "Comment Author Name": "",
                **({} if premium is None else {"Comment Author Premium": premium})}

    pd.DataFrame({"Group": ["@g", "@g"], "Message ID": [1, 2],
                  "Comments List": [json.dumps([comment(7, True), comment(8, False), comment(9)]),
                                    json.dumps([comment(7, False)])],
                  "Author ID": [8, 10], "Author Username": ["u8", "u10"],
                  "Author Access Hash": pd.array([80, 100], dtype="Int64"), "Author Name": ["", ""],
                  "Author Premium": [False, True],
                  "Date": pd.to_datetime(["2026-04-01 12:00:00", "2026-05-02 00:00:00"])}).to_parquet(src)
    pd.DataFrame({"Reactor ID": [8, 11], "Reactor Username": ["u8", "u11"],
                  "Reactor Access Hash": pd.array([80, 110], dtype="Int64"), "Reactor Name": ["", ""],
                  "Reactor Premium": [True, False]}).to_parquet(tmp_path / "x_reactors.parquet")

    p = read_table(participants(str(src), str(tmp_path / "people.parquet"))).set_index("ID")
    assert {pid: bool(p.loc[pid, "Premium"]) for pid in p.index} == {7: True, 8: True, 9: False, 10: True, 11: False}


def test_filter_ignores_case(tmp_path):
    """As the scrape's own keyword filter: «крипта» finds a post that starts with «Крипта»."""
    pd.DataFrame({"Content": ["Крипта растёт", "погода", None]}).to_parquet(tmp_path / "in.parquet")
    filter_keywords(str(tmp_path / "in.parquet"), str(tmp_path / "f"), "Content", ["крипта"], 10)
    out = pd.read_excel(tmp_path / "f_unique.xlsx")
    assert out["Content"].tolist() == ["Крипта растёт"]
    assert out["крипта"].tolist() == [1]


def test_summary_and_links_read_only_the_columns_they_use(tmp_path, monkeypatch):
    import scraper.analysis as analysis

    path = tmp_path / "in_posts.parquet"
    pd.DataFrame({"Date": ["2024-01-05"], "Group": ["@a"], "Comments": [1], "Content": ["t.me/foo"],
                  "Comments List": ["[]"]}).to_parquet(path)
    asked = []
    real = analysis.read_table
    monkeypatch.setattr(analysis, "read_table", lambda p, columns=None: asked.append(columns) or real(p, columns))

    analysis.summary(str(path), str(tmp_path / "s"), "Date", "Group", "Comments")
    analysis.links(str(path), str(tmp_path / "l"))
    # a big scrape's Comments List (~20 KB a post) is never loaded for them
    assert asked == [["Date", "Group", "Comments"], ["Content"]]


class TestReadPreview:
    def test_cut_never_splits_an_entity(self):
        from modules.analysis_tools import read_preview

        df = pd.DataFrame({"c": ["&" * 400] * 10})
        out = read_preview(df)
        body = out[len("<pre>"):out.index("</pre>")]
        assert html.escape(html.unescape(body)) == body  # well-formed escaping


class TestReadPreviewUtf16:
    def test_emoji_preview_fits(self):
        from modules.analysis_tools import read_preview

        out = read_preview(pd.DataFrame({"c": ["😀" * 1000] * 10}))
        body = out[len("<pre>"):out.index("</pre>")]
        assert len(html.unescape(body).encode("utf-16-le")) // 2 <= 3501


class TestAnalysisBadInputReported:
    def test_systemexit_is_reported_and_frees_slot(self, tmp_path):
        from bot.routers import scraping

        missing = str(tmp_path / "nope_*.parquet")  # combine -> resolve_inputs: "No files match"

        m = Message(missing)
        manager = JobManager()
        state = State({"tool": "combine", "only_project": "P"})
        asyncio.run(scraping.analysis.analysis_file_text(m, state, manager))  # must not raise

        assert any("Ошибка" in r and "Нет файлов по шаблону" in r for r in m.texts)
        assert manager.active is False  # slot released on the error path


def test_read_preview_escapes_html():
    import pandas as pd

    from modules.analysis_tools import read_preview

    df = pd.DataFrame({"Content": ["check <b>x</b> & http://y", "a < b"]})
    out = read_preview(df)

    # the raw content's '<' and '&' must be escaped so Telegram HTML parsing won't 400
    assert "<b>x</b>" not in out
    assert "&lt;" in out and "&amp;" in out
    assert out.startswith("<pre>") and "</pre>" in out


def test_read_preview_truncates():
    import pandas as pd

    from modules.analysis_tools import read_preview

    df = pd.DataFrame({"Content": ["x" * 10000]})
    out = read_preview(df)
    assert "…" in out and len(out) < 4096


def test_the_combine_tool_s_hint_reaches_telegram_as_valid_html(monkeypatch):
    from bot.routers.scraping import analysis
    from modules import scraped_files

    monkeypatch.setattr(scraped_files, "scrape_posts", lambda project: [])
    state = State({"only_project": "P", "analysis_token": "t"})
    callback = Callback()
    asyncio.run(analysis.analysis_tool(callback, ChoiceCB(scope="an_tool", value="combine.t"), state))
    text, markup = callback.message.shown[0]
    # «<имя>» unescaped is an unknown tag to Telegram: the message would never be sent
    assert "&lt;имя&gt;_posts_combined" in text and "<имя>" not in text
    assert "Нажмите кнопку" not in text and button_texts(markup) == ["⬅️ К утилитам", "✖️ Отмена"]  # no file to press


def test_the_analysis_menu_leads_back_to_its_own_project():
    from bot.routers.scraping import analysis

    msg = Message()
    asyncio.run(analysis.analysis_project(msg, State(), ns(name="P", id=7)))
    text, markup = msg.shown[0]
    assert text.startswith(f"📁 <b>P</b> › <b>{COLLECT}</b> › <b>🔬 Анализ файлов</b>")
    back = NavCB.unpack(markup.inline_keyboard[-1][0].callback_data)
    assert (back.screen, back.project) == (COLLECT, 7)  # never whichever project is current later
