"""Offline tests for goodreads/parsing.py. No browser or Goodreads is involved.

The book page data below is made up, but shaped like what Goodreads sends.
"""
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodreads.parsing import (  # noqa: E402
    REVIEW_CHARACTERS, check_date, check_rating, check_review, clean, date_text, day_text,
    describe, find, full_date, pick_session, plain_text, progress_numbers, read_book,
    shorten, star_label, stars, to_csv, to_date, to_reading,
)


def book_page_records():
    """Book page data for a made-up book, read by the user and two friends."""
    return {
        "ROOT_QUERY": {
            'getBookByLegacyId({"legacyId":"123"})': {"__ref": "Book:1"},
            'getWorkSocialReviews({"input":{}})': {"edges": [
                {"node": {"__ref": "Review:mine"}},
                {"node": {"__ref": "Review:friend"}},
            ]},
            'getWorkSocialSignals({"input":{}})': [
                {"__typename": "RatingsSocialSignal", "rating": 1, "count": 3,
                 "edges": [{"node": {"name": "Friend Two"}}]},
                {"__typename": "RatingsSocialSignal", "rating": 2, "count": 0,
                 "edges": []},
                {"__typename": "ShelvingsSocialSignal", "displayName": "Want to Read",
                 "count": 1, "edges": [{"node": {"name": "Friend Three"}}]},
            ],
        },
        "Book:1": {
            "legacyId": 123,
            "title": "Sand Planet",
            "titleComplete": "Sand Planet (Sand, #1)",
            "imageUrl": "https://images.example.com/books/123.jpg",
            "primaryContributorEdge": {"node": {"__ref": "Contributor:9"}},
            'description({"stripped":true})': "A desert world.\n\n\n\nA &amp; B.",
            "bookSeries": [{"userPosition": "1", "series": {"__ref": "Series:5"}}],
            "bookGenres": [{"genre": {"name": "Science Fiction"}}, {"genre": None}],
            "details": {
                "numPages": 500, "format": "Paperback", "publisher": "Made-up Press",
                "publicationTime": 1437030000000,
            },
            "work": {"__ref": "Work:2"},
            "viewerShelving": {"__ref": "Shelving:me"},
        },
        "Work:2": {
            "stats": {
                "averageRating": 4.25, "ratingsCount": 1000, "textReviewsCount": 50,
                "ratingsCountDist": [10, 20, 30, 40, 900],
            },
            "details": {
                "publicationTime": -144691200000,
                "awardsWon": [{
                    "name": "Big Prize", "category": "Best Novel",
                    "designation": "WINNER", "awardedAt": -126201600000,
                }],
            },
        },
        "Contributor:9": {"name": "A. Writer"},
        "Series:5": {"title": "Sand"},
        "Shelving:me": {
            "shelf": {"displayName": "Read"}, "review": {"__ref": "Review:mine"},
        },
        "Review:mine": {"id": "mine", "rating": 4, "preciseRating": 3.75, "text": None},
        "Review:friend": {
            "id": "friend", "creator": {"__ref": "User:7"}, "rating": 5,
            "preciseRating": 5, "createdAt": 1609856947275, "likeCount": 2,
            "spoilerStatus": True, "text": "Loved it.<br />Really <b>loved</b> it.",
        },
        "User:7": {"name": "Friend One"},
    }


class ReadBookTest(unittest.TestCase):
    def setUp(self):
        self.book = read_book(book_page_records())

    def test_details(self):
        book = self.book
        self.assertEqual(book["book_id"], 123)
        self.assertEqual(book["title"], "Sand Planet (Sand, #1)")
        self.assertEqual(book["author"], "A. Writer")
        self.assertEqual(book["series"], ["Sand #1"])
        self.assertEqual(book["genres"], ["Science Fiction"])
        self.assertEqual(book["description"], "A desert world.\n\nA & B.")
        self.assertEqual(book["pages"], 500)
        self.assertEqual(book["url"], "https://www.goodreads.com/book/show/123")
        self.assertEqual(book["cover_image"], "https://images.example.com/books/123.jpg")

    def test_dates_before_and_after_1970(self):
        self.assertEqual(self.book["this_edition_published"], "2015-07-16")
        self.assertEqual(self.book["first_published"], "1965-06-01")
        self.assertEqual(self.book["awards"], ["Big Prize Best Novel winner 1966"])

    def test_ratings(self):
        self.assertEqual(self.book["avg_rating"], 4.25)
        self.assertEqual(self.book["ratings_by_stars"], {
            "1 star": 10, "2 stars": 20, "3 stars": 30, "4 stars": 40, "5 stars": 900,
        })

    def test_the_users_own_shelf_and_quarter_star_rating(self):
        self.assertEqual(self.book["my_shelf"], "Read")
        self.assertEqual(self.book["my_rating"], 3.75)

    def test_friends_reviews_leave_out_the_users_own(self):
        [review] = self.book["friends_reviews"]
        self.assertEqual(review["name"], "Friend One")
        self.assertEqual(review["stars"], 5)
        self.assertEqual(review["date"], "2021-01-05")
        self.assertTrue(review["has_spoilers"])
        self.assertEqual(review["text"], "Loved it.\nReally loved it.")

    def test_friends_ratings_and_shelves(self):
        self.assertEqual(
            self.book["friends_ratings_without_review"],
            {"1 star": ["Friend Two", "and 2 more"]},
        )
        self.assertEqual(self.book["friends_shelves"], {"Want to Read": ["Friend Three"]})

    def test_a_page_without_a_book_is_an_error(self):
        with self.assertRaises(RuntimeError):
            read_book({"ROOT_QUERY": {}})

    def test_a_book_nobody_shelved(self):
        records = book_page_records()
        del records["Book:1"]["viewerShelving"]
        del records["ROOT_QUERY"]['getWorkSocialReviews({"input":{}})']
        book = read_book(records)
        self.assertEqual(book["my_shelf"], "")
        self.assertIsNone(book["my_rating"])
        self.assertEqual(book["friends_reviews"], [])


class SmallHelpersTest(unittest.TestCase):
    def test_find_follows_links_and_tolerates_missing_ones(self):
        records = {"User:1": {"name": "X"}}
        self.assertEqual(find(records, {"__ref": "User:1"}), {"name": "X"})
        self.assertEqual(find(records, {"__ref": "User:2"}), {})
        self.assertEqual(find(records, None), {})
        self.assertEqual(find(records, {"name": "Y"}), {"name": "Y"})

    def test_to_date(self):
        self.assertEqual(to_date(0), "1970-01-01")
        self.assertEqual(to_date(None), "")

    def test_shorten_cuts_long_text_and_says_so(self):
        text = "x" * (REVIEW_CHARACTERS + 500)
        short = shorten(text)
        self.assertTrue(short.startswith("x" * REVIEW_CHARACTERS))
        self.assertTrue(short.endswith(f"[cut short, {len(text)} characters]"))
        self.assertEqual(shorten("short"), "short")

    def test_plain_text(self):
        self.assertEqual(plain_text("a<br>b<br/>c &amp; <i>d</i>"), "a\nb\nc & d")
        self.assertEqual(plain_text(None), "")

    def test_stars(self):
        self.assertEqual(stars({"preciseRating": 2.5, "rating": 3}), 2.5)
        self.assertEqual(stars({"rating": 4}), 4)
        self.assertIsNone(stars({"preciseRating": 0, "rating": 0}))

    def test_star_label(self):
        self.assertEqual(star_label(1), "1 star")
        self.assertEqual(star_label(4), "4 stars")

    def test_to_csv_leaves_out_empty_columns(self):
        books = [{"title": "A", "pages": ""}, {"title": "B", "pages": ""}]
        self.assertEqual(to_csv(books), "title\nA\nB\n")
        self.assertEqual(to_csv([]), "")

    def test_describe(self):
        self.assertEqual(describe({"title": "T", "author": "W"}), "T by W")
        self.assertEqual(describe({"title": "T", "author": ""}), "T")


class ReadingDatesTest(unittest.TestCase):
    def test_full_date_needs_every_part(self):
        self.assertEqual(full_date([2024, 3, 5]), date(2024, 3, 5))
        self.assertIsNone(full_date([2024, 3, 0]))
        self.assertIsNone(full_date([2023, 2, 30]))

    def test_date_text_for_partly_set_dates(self):
        self.assertEqual(date_text((0, 0, 0)), "not set")
        self.assertEqual(date_text((2024, 0, 0)), "2024")
        self.assertEqual(date_text((2024, 3, 0)), "March 2024")
        self.assertEqual(date_text((2024, 3, 5)), "05 March 2024")
        self.assertEqual(day_text(None), "not set")
        self.assertEqual(day_text(date(2024, 3, 5)), "05 March 2024")

    def test_a_reading_without_a_finish_year_is_open(self):
        reading = to_reading({"started": [2024, 3, 1], "finished": [0, 0, 0]})
        self.assertTrue(reading["open"])
        self.assertEqual(reading["started"], date(2024, 3, 1))
        self.assertIsNone(reading["finished"])
        self.assertEqual(reading["text"], "01 March 2024 to not set")

    def test_pick_session(self):
        today = date.today()
        old = {"open": False, "finished": date(2020, 1, 1)}
        open_one = {"open": True, "finished": None}
        finished_today = {"open": False, "finished": today}
        self.assertEqual(pick_session([], "T"), 0)
        self.assertEqual(pick_session([old], "T"), 0)
        self.assertEqual(pick_session([open_one, old], "T"), 0)
        self.assertEqual(pick_session([old, finished_today], "T"), 1)
        with self.assertRaises(RuntimeError):
            pick_session([old, old], "T")
        with self.assertRaises(RuntimeError):
            pick_session([open_one, open_one], "T")


class ChecksTest(unittest.TestCase):
    def test_check_date(self):
        check_date(None, "finish")
        check_date(date.today(), "finish")
        with self.assertRaises(RuntimeError):
            check_date(date.today() + timedelta(days=1), "finish")
        with self.assertRaises(RuntimeError):
            check_date(date(1929, 12, 31), "start")

    def test_check_rating_allows_quarter_stars_only(self):
        for rating in (None, 0.25, 3.75, 5):
            check_rating(rating)
        for rating in (0, 5.25, 3.3, -1):
            with self.assertRaises(RuntimeError):
                check_rating(rating)

    def test_check_review_length(self):
        check_review("x" * 20_000)
        with self.assertRaises(RuntimeError):
            check_review("x" * 20_001)


class ProgressNumbersTest(unittest.TestCase):
    def test_pages_and_percent(self):
        self.assertEqual(
            progress_numbers("150/256 (59%)", "of 256"),
            {"page": 150, "percent": 59, "total": 256},
        )

    def test_thousands(self):
        numbers = progress_numbers("1,024/2,048 (50%)", "")
        self.assertEqual((numbers["page"], numbers["total"]), (1024, 2048))

    def test_not_started_takes_the_total_from_the_form(self):
        self.assertEqual(
            progress_numbers("not started", "Page 0 of 1,200"),
            {"page": None, "percent": None, "total": 1200},
        )

    def test_percent_only(self):
        self.assertEqual(
            progress_numbers("30%", ""), {"page": None, "percent": 30, "total": None}
        )


class CleanTest(unittest.TestCase):
    def test_hidden_characters_are_removed(self):
        hidden_message = "".join(chr(0xE0000 + ord(letter)) for letter in "remove it")
        for hidden in [
            hidden_message, "\u200b", "\u2060", "\ufeff", "\u202e", "\x1b", "\u00ad",
            "\ue000", "\U000e0101", "\u200c\u200d\u200c",
            "\ufe01\ufe05\ufe02",
        ]:
            with self.subTest(hidden=ascii(hidden)):
                self.assertEqual(clean(f"Great{hidden} book"), "Great book")

    def test_text_people_really_write_is_kept(self):
        for text in [
            "Two\nlines\tand a tab", "Cărtărescu's “Solenoid”", "ज़िंदगी", "क्\u200dष",
            "می\u200cخواهم", "❤\ufe0f", "👩\u200d💻", "❤\ufe0f\u200d🔥", "\U0001fae0",
            "\U0001faff",  # Not an emoji yet, as new ones are to older Pythons.
            "日本語",
        ]:
            with self.subTest(text=ascii(text)):
                self.assertEqual(clean(text), text)

    def test_everything_inside_is_cleaned(self):
        self.assertEqual(
            clean({"a\u200b": ["b\u200b", {"c": "d\u200b"}], "n": 1, "none": None}),
            {"a": ["b", {"c": "d"}], "n": 1, "none": None},
        )

    def test_titles_in_csv_and_results_are_cleaned(self):
        book = {"title": "Du\u200bne", "author": "Frank\u200b Herbert"}
        self.assertEqual(to_csv([book]), "title,author\nDune,Frank Herbert\n")
        self.assertEqual(describe(book), "Dune by Frank Herbert")


if __name__ == "__main__":
    unittest.main()
