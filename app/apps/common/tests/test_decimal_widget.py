from decimal import Decimal

from django import forms
from django.test import SimpleTestCase

from apps.common.widgets.decimal import ArbitraryDecimalDisplayNumberInput


class AmountForm(forms.Form):
    amount = forms.DecimalField(widget=ArbitraryDecimalDisplayNumberInput())


class ArbitraryDecimalDisplayNumberInputTests(SimpleTestCase):
    def test_text_that_is_not_a_number_is_a_field_error(self):
        for text in ("-", "abc", "1-2"):
            with self.subTest(text=text):
                form = AmountForm({"amount": text})
                self.assertEqual(form.errors["amount"].as_data()[0].code, "invalid")
                # The form is shown again with what was typed
                self.assertIn(f'value="{text}"', str(form["amount"]))

    def test_number_that_cannot_be_formatted_is_shown_as_typed(self):
        for text in ("NaN", "Infinity", "1e999999999"):
            with self.subTest(text=text):
                form = AmountForm({"amount": text})
                self.assertIn(f'value="{Decimal(text)}"', str(form["amount"]))

    def test_blank_initial_value_is_rendered(self):
        # /add/?amount=%20 passes the text as the initial value
        self.assertIn('name="amount"', str(AmountForm(initial={"amount": " "})["amount"]))

    def test_number_is_still_converted(self):
        form = AmountForm({"amount": " -12.50 "})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["amount"], Decimal("-12.50"))
