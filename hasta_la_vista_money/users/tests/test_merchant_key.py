from django.test import TestCase

from hasta_la_vista_money.users.services.merchant_key import (
    is_person_transfer,
    is_universal_marketplace,
    merchant_key,
    row_merchant_key,
)


class MerchantKeyNormalizationTest(TestCase):
    def test_one_merchant_with_terminals_cities_and_prefixes(self) -> None:
        cases = {
            'SUPERMARKET SPAR MOSCOW 1234': 'SPAR',
            'SPAR NOVOSIBIRSK 5678': 'SPAR',
            'PMP SPAR 99': 'SPAR',
            'MOSCOW YANDEX*OBLAKO': 'YANDEX OBLAKO',
            'MEGAFON NO3DS_NOCVC': 'MEGAFON',
        }
        for text, key in cases.items():
            with self.subTest(text=text):
                self.assertEqual(merchant_key(text), key)

    def test_one_marketplace_is_one_key(self) -> None:
        """Every purpose of one marketplace shares a single key."""
        self.assertEqual(merchant_key('Ozon'), 'OZON')
        self.assertEqual(
            merchant_key(
                'Оплата товаров/услуг на Платформе Ozon, заказ № 0814.',
            ),
            'OZON',
        )
        self.assertEqual(
            merchant_key(
                'Возврат оплаты за товары/услуги, купленные на Платформе '
                'Ozon, заказ № 0814. Без НДС.',
            ),
            'OZON',
        )
        self.assertEqual(
            merchant_key(
                'Оплата покупки 1130.00 RUB wb_lvszvrpwpn_ytj. '
                'Осуществлен через СБП',
            ),
            'WB',
        )
        self.assertEqual(merchant_key('OZONRU'), 'OZON')
        self.assertEqual(
            merchant_key('OZONRU 12.03.2025 1234'),
            'OZON',
        )

    def test_bank_wrappers_are_removed(self) -> None:
        cases = {
            'Оплата покупки по карте ****1234 ПЯТЁРОЧКА': 'ПЯТЁРОЧКА',
            'Операция по карте ****8707 ПЯТЁРОЧКА': 'ПЯТЁРОЧКА',
            'Со счета: 40817810000000000001 ПЯТЁРОЧКА': 'ПЯТЁРОЧКА',
            'ПЯТЁРОЧКА Без НДС': 'ПЯТЁРОЧКА',
            (
                'Оплата покупки 734.00 RUB 66340 PYATEROCHKA. '
                'Осуществлен через СБП'
            ): 'PYATEROCHKA',
        }
        for text, key in cases.items():
            with self.subTest(text=text):
                self.assertEqual(merchant_key(text), key)

    def test_technical_prefixes_and_suffixes_are_removed(self) -> None:
        cases = {
            'PMP STRELKACARD13.': 'STRELKACARD',
            'PMP STRELKACARD1_1': 'STRELKACARD',
            'PMP STRELKACARD2_1': 'STRELKACARD',
            'PMP STRELKACARD11.': 'STRELKACARD',
            '3DI2 NALOG. RU': 'NALOG',
            'АПТЕКА 77-278_SBP': 'АПТЕКА',
            'PMP CPPK- 2000753- BPA20': 'CPPK BPA',
        }
        for text, key in cases.items():
            with self.subTest(text=text):
                self.assertEqual(merchant_key(text), key)

    def test_short_names_keep_their_digits(self) -> None:
        cases = {
            'PMP CH50103': 'CH50103',
            'WB': 'WB',
        }
        for text, key in cases.items():
            with self.subTest(text=text):
                self.assertEqual(merchant_key(text), key)

    def test_spaces_between_significant_words_are_kept(self) -> None:
        self.assertEqual(merchant_key('YANDEX  MARKET'), 'YANDEX MARKET')
        self.assertEqual(
            merchant_key('ОПЛАТА ПО КАРТЕ KQJY **4077 09PXC RUB 1080.00'),
            'KQJY PXC',
        )

    def test_city_is_removed_only_at_the_edges(self) -> None:
        self.assertEqual(
            merchant_key('SPAR MOSCOW LENINA'),
            'SPAR MOSCOW LENINA',
        )
        self.assertEqual(merchant_key('MOSCOW SPAR RU'), 'SPAR')

    def test_dates_amounts_and_order_numbers_are_removed(self) -> None:
        cases = {
            'МАГНИТ 12.03.2025': 'МАГНИТ',
            'МАГНИТ 1234.56': 'МАГНИТ',
            'МАГНИТ заказ 4471': 'МАГНИТ ЗАКАЗ',
        }
        for text, key in cases.items():
            with self.subTest(text=text):
                self.assertEqual(merchant_key(text), key)

    def test_blank_and_number_only_text_gives_no_key(self) -> None:
        for text in (None, '', '   ', '123456', '**** 1234'):
            with self.subTest(text=text):
                self.assertEqual(merchant_key(text), '')

    def test_key_is_capped_to_the_stored_field_length(self) -> None:
        self.assertLessEqual(len(merchant_key('Я' * 400)), 250)


class PersonTransferTest(TestCase):
    def test_person_and_own_transfers_are_recognised(self) -> None:
        descriptions = (
            'Перевод на карту',
            'Перевод от С. Цмзкжмтсп Тцнрщхмдвндс',
            (
                'Перевод H39773348627886L0S100 79045693254 через СБП. '
                'Отправитель: Цмзкжмтсп С. Без НДС.'
            ),
            'Перевод собственных средств',
            'Перевод средств по номеру телефона',
            'Перевод на номер 8926607781508. Получатель: Вбтгфгв Г.',
            'C2C перевод',
            'OWN_C2C',
            'Перевод по номеру +7 900 123-45-67',
            'Входящий перевод от И. И.',
            'Исходящий перевод на карту другого банка',
            'СБП перевод Иванову Ивану',
            'Зачисление средств по переводу',
        )
        for description in descriptions:
            with self.subTest(description=description):
                self.assertTrue(is_person_transfer(description))
                self.assertEqual(row_merchant_key(description), '')

    def test_merchant_purchase_is_not_a_person_transfer(self) -> None:
        descriptions = (
            (
                'Оплата покупки 734.00 RUB 66340 PYATEROCHKA. Осуществлен '
                'через СБП'
            ),
            'Покупки Ozon',
            'МАГНИТ 1234',
            'MEGAFON NO3DS_NOCVC',
        )
        for description in descriptions:
            with self.subTest(description=description):
                self.assertFalse(is_person_transfer(description))
                self.assertNotEqual(row_merchant_key(description), '')

    def test_row_key_normalises_a_purchase(self) -> None:
        self.assertEqual(
            row_merchant_key('Оплата покупки 1000.00 RUB ПЯТЁРОЧКА'),
            'ПЯТЁРОЧКА',
        )

    def test_bank_hint_of_the_row_blocks_a_person_key(self) -> None:
        """A row labelled as a transfer keeps no key from its text."""
        self.assertEqual(
            row_merchant_key(
                'ИВАНОВ ИВАН ИВАНОВИЧ',
                bank_hint='Перевод на карту',
            ),
            '',
        )
        self.assertEqual(
            row_merchant_key(
                'Оплата покупки 1000.00 RUB ПЯТЁРОЧКА',
                bank_hint='Супермаркеты',
            ),
            'ПЯТЁРОЧКА',
        )


class UniversalMarketplaceTest(TestCase):
    def test_marketplaces_are_recognised_case_insensitively(self) -> None:
        for key in ('OZON', 'ozon', 'WILDBERRIES', 'WB', 'YANDEX MARKET'):
            with self.subTest(key=key):
                self.assertTrue(is_universal_marketplace(key))

    def test_other_merchants_are_not_marketplaces(self) -> None:
        for key in ('МАГНИТ', 'PYATEROCHKA', '', 'YANDEX OBLAKO'):
            with self.subTest(key=key):
                self.assertFalse(is_universal_marketplace(key))
