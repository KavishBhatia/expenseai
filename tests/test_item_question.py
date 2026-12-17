"""The chat asks 'what was this for?' itself (no model involved) for a store and an amount only."""
import unittest

from expense_tracker_agent import item_question
from expense_tracker_agent.item_question import ASK, SEND, QUESTION


class TestDecide(unittest.TestCase):
    def setUp(self):
        item_question.reset()

    def test_store_and_amount_only_asks(self):
        for text in ("1.29 at Netto", "Edeka 4.5", "12.4 at dm", "2€ Lidl", "Rewe 8,40",
                     "8 at Aldi", "9 at Kaufland", "7 at Rossmann", "15 at Amazon", "3 at Müller",
                     "5 at Action", "6 at Tedi", "4 at Woolworth"):
            with self.subTest(text=text):
                item_question.reset()
                self.assertEqual(item_question.decide(text), (ASK, QUESTION))

    def test_date_prefix_from_the_date_picker_is_ignored(self):
        self.assertEqual(item_question.decide("On 2026-12-17: 1.29 at Netto"), (ASK, QUESTION))

    def test_message_that_says_what_it_was_is_sent_on(self):
        for text in ("4.5 at Edeka for milk", "beer at Edeka 4", "12 at dm for shampoo", "5 beer at Lidl"):
            with self.subTest(text=text):
                self.assertEqual(item_question.decide(text), (SEND, text))

    def test_other_merchants_are_sent_on(self):
        for text in ("5 at McDonald's", "20 at Shell", "On 2026-12-17: 7.3 at Starbucks"):
            with self.subTest(text=text):
                self.assertEqual(item_question.decide(text), (SEND, text))

    def test_not_an_expense_is_sent_on(self):
        for text in ("how much did I spend", "show Edeka", "total at Edeka this month", ""):
            with self.subTest(text=text):
                self.assertEqual(item_question.decide(text), (SEND, text))

    def test_the_answer_is_joined_to_the_waiting_expense(self):
        item_question.decide("On 2026-12-17: 1.29 at Netto")
        self.assertEqual(item_question.decide("beer"),
                         (SEND, "On 2026-12-17: 1.29 at Netto for beer"))

    def test_after_the_answer_nothing_is_waiting_any_more(self):
        item_question.decide("1.29 at Netto")
        item_question.decide("beer")
        self.assertEqual(item_question.decide("beer"), (SEND, "beer"))

    def test_a_new_expense_instead_of_an_answer_drops_the_waiting_one(self):
        item_question.decide("1.29 at Netto")
        self.assertEqual(item_question.decide("5 at Shell"), (SEND, "5 at Shell"))
        self.assertEqual(item_question.decide("beer"), (SEND, "beer"))

    def test_a_question_or_a_long_text_is_not_taken_as_the_answer(self):
        for text in ("how much did I spend today?", "show me my spending for the whole month please"):
            with self.subTest(text=text):
                item_question.reset()
                item_question.decide("1.29 at Netto")
                self.assertEqual(item_question.decide(text), (SEND, text))

    def test_a_second_store_only_message_asks_again(self):
        item_question.decide("1.29 at Netto")
        self.assertEqual(item_question.decide("4.5 at Edeka"), (ASK, QUESTION))
        self.assertEqual(item_question.decide("milk"), (SEND, "4.5 at Edeka for milk"))

    def test_the_waiting_expense_expires(self):
        clock = [1000.0]
        item_question.decide("1.29 at Netto", now=lambda: clock[0])
        clock[0] += item_question.WAIT_SECONDS + 1
        self.assertEqual(item_question.decide("beer", now=lambda: clock[0]), (SEND, "beer"))


class TestChatPage(unittest.TestCase):
    """The web chat uses it; the Apple Pay Shortcut does not."""

    def test_shortcut_module_does_not_use_the_question(self):
        import inspect
        from expense_tracker_agent import shortcut
        self.assertNotIn("item_question", inspect.getsource(shortcut))


if __name__ == "__main__":
    unittest.main()
