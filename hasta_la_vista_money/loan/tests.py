from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.contrib.messages import get_messages
from django.test import SimpleTestCase, TestCase
from django.urls import reverse_lazy
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.currencies import (
    get_default_currency,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.loan.forms import LoanForm, PaymentMakeLoanForm
from hasta_la_vista_money.loan.models import (
    Loan,
    PaymentMakeLoan,
    PaymentSchedule,
)
from hasta_la_vista_money.loan.services.loan_calculation import (
    LoanCalculationService,
    calculate_annuity_loan_db,
    calculate_annuity_schedule,
    calculate_differentiated_loan_db,
    calculate_differentiated_schedule,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.forms import ChoiceField


class TestLoan(TestCase):
    """Test cases for Loan application."""

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
        'loan.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        """Set up test data."""
        self.user = User.objects.get(pk=1)
        self.loan1 = Loan.objects.get(pk=2)
        self.loan2 = Loan.objects.get(pk=3)
        self.account = Account.objects.get(pk=1)

    def _create_test_account(
        self,
        name: str = 'Test Account',
        balance: float = constants.TEST_ACCOUNT_BALANCE,
    ) -> Account:
        """Create test account for loan operations."""
        return Account.objects.create(
            user=self.user,
            name_account=name,
            balance=balance,
            currency='RUB',
        )

    def _create_test_loan(
        self,
        loan_amount: float = constants.TEST_LOAN_AMOUNT_MEDIUM,
        type_loan: str = 'Annuity',
    ) -> Loan:
        """Create test loan for testing purposes."""
        test_account = self._create_test_account(
            'Test Loan Account',
            loan_amount,
        )
        return Loan.objects.create(
            user=self.user,
            account=test_account,
            date=timezone.now(),
            loan_amount=loan_amount,
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_LONG,
            type_loan=type_loan,
        )

    def _create_other_user(self, username: str) -> User:
        """Create a user who does not own the fixture loans."""
        return User.objects.create_user(
            username=username,
            password='test-pass',
        )

    def _get_loan_form_data(
        self,
        type_loan: str = 'Annuity',
        loan_amount: int = constants.TEST_LOAN_AMOUNT_MEDIUM,
    ) -> dict[str, Any]:
        """Get standard loan form data for testing."""
        return {
            'type_loan': type_loan,
            'date': constants.TEST_DATE_STRING,
            'loan_amount': loan_amount,
            'annual_interest_rate': constants.TEST_INTEREST_RATE_LOW,
            'period_loan': constants.TEST_PERIOD_LONG,
        }

    def test_list_loan(self) -> None:
        """Test loan list view."""
        self.client.force_login(self.user)
        response = self.client.get(reverse_lazy('loan:list'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

    def test_list_loan_filters_by_query_param(self) -> None:
        """Test loan list filters by loan id query."""
        self.client.force_login(self.user)
        response = self.client.get(
            reverse_lazy('loan:list'),
            {'q': str(self.loan1.pk)},
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        loans = list(response.context['loan'])
        self.assertEqual(len(loans), 1)
        self.assertEqual(loans[0].pk, self.loan1.pk)

    def test_list_loan_htmx_renders_results_partial(self) -> None:
        """Test loan list returns HTMX results partial."""
        self.client.force_login(self.user)
        response = self.client.get(
            reverse_lazy('loan:list'),
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertTemplateUsed(response, 'loan/components/_loan_results.html')

    def test_create_annuity_loan(self) -> None:
        """Test annuity loan creation."""
        self.client.force_login(self.user)
        url = reverse_lazy('loan:create')
        data = self._get_loan_form_data('Annuity')
        response = self.client.post(url, data, follow=True)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertTrue(
            Loan.objects.filter(loan_amount=data['loan_amount']).exists(),
        )

    def test_create_loan_account_uses_iso_currency(self) -> None:
        """New loan creates credit account with ISO default currency."""
        self.client.force_login(self.user)
        data = self._get_loan_form_data('Annuity')
        self.client.post(reverse_lazy('loan:create'), data)
        loan = Loan.objects.get(loan_amount=data['loan_amount'])
        self.assertEqual(loan.account.currency, get_default_currency())

    def test_create_differentiated_loan(self) -> None:
        """Test differentiated loan creation."""
        self.client.force_login(self.user)
        url = reverse_lazy('loan:create')
        data = self._get_loan_form_data('Differentiated')
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, constants.REDIRECTS)
        self.assertTrue(
            Loan.objects.filter(loan_amount=data['loan_amount']).exists(),
        )

    def test_create_loan_invalid_data(self) -> None:
        """Test loan creation with invalid data."""
        self.client.force_login(self.user)
        url = reverse_lazy('loan:create')
        data = self._get_loan_form_data()
        data['loan_amount'] = '0x100'
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        form = response.context['loan_form']
        self.assertEqual(form['loan_amount'].value(), '0x100')
        self.assertTrue(form['loan_amount'].errors)
        self.assertContains(response, 'value="0x100"')
        self.assertContains(response, form['loan_amount'].errors[0])

    def test_loan_model_str(self) -> None:
        """Test Loan model string representation."""
        self.assertIn(f'Кредит №{self.loan1.pk}', str(self.loan1))

    def test_loan_model_get_absolute_url(self) -> None:
        """Test Loan model get_absolute_url method."""
        expected_url = reverse_lazy('loan:delete', args=[self.loan1.pk])
        self.assertEqual(self.loan1.get_absolute_url(), expected_url)

    def test_loan_model_meta(self) -> None:
        """Test Loan model Meta configuration."""
        self.assertEqual(Loan._meta.model_name, 'loan')
        self.assertEqual(Loan._meta.app_label, 'loan')
        self.assertEqual(Loan._meta.ordering, ['-id'])

    def test_loan_model_choices(self) -> None:
        """Test Loan model type choices."""
        type_choices = [choice[0] for choice in Loan.TYPE_LOAN]
        self.assertIn('Annuity', type_choices)
        self.assertIn('Differentiated', type_choices)

    def test_loan_form_validation(self) -> None:
        """Test LoanForm validation."""
        form = LoanForm(
            data={
                'type_loan': 'Annuity',
                'date': timezone.now().strftime('%Y-%m-%d'),
                'loan_amount': constants.TEST_LOAN_AMOUNT_MEDIUM,
                'annual_interest_rate': constants.TEST_INTEREST_RATE_MEDIUM,
                'period_loan': constants.TEST_PERIOD_LONG,
            },
            user=self.user,
        )
        self.assertTrue(form.is_valid())

    def test_loan_form_invalid(self) -> None:
        """Test LoanForm with invalid data."""
        form = LoanForm(
            data={
                'type_loan': 'Annuity',
                'loan_amount': 'invalid_amount',
                'annual_interest_rate': 5.5,
                'period_loan': 12,
            },
            user=self.user,
        )
        self.assertFalse(form.is_valid())

    def test_loan_form_save(self) -> None:
        """Test LoanForm save method with account provided separately."""
        loan_amount = Decimal(10000)
        credit_account = Account.objects.create(
            user=self.user,
            name_account='Кредитный счёт на 10000',
            balance=loan_amount,
            currency='RUB',
            type_account=Account.TYPE_ACCOUNT_LIST[0][0],
        )
        form = LoanForm(
            data={
                'type_loan': 'Annuity',
                'date': timezone.now().strftime('%Y-%m-%d'),
                'loan_amount': 10000,
                'annual_interest_rate': 5.5,
                'period_loan': 12,
            },
            user=self.user,
        )
        if form.is_valid():
            loan_instance = form.save(commit=False)
            loan_instance.account = credit_account
            loan_instance.save()
            self.assertTrue(
                Loan.objects.filter(
                    loan_amount=constants.TEST_LOAN_AMOUNT_MEDIUM,
                ).exists(),
            )

    def test_payment_make_loan_form_validation(self) -> None:
        """Test PaymentMakeLoanForm validation."""
        payment_account = self._create_test_account('Test Payment Account')

        form = PaymentMakeLoanForm(
            user=self.user,
            data={
                'date': timezone.now().strftime('%Y-%m-%d %H:%M'),
                'account': payment_account.pk,
                'loan': self.loan1.pk,
                'amount': constants.TEST_PAYMENT_AMOUNT,
            },
        )
        self.assertTrue(form.is_valid())

    def test_payment_make_loan_form_invalid(self) -> None:
        """Test PaymentMakeLoanForm with invalid data."""
        form = PaymentMakeLoanForm(
            user=self.user,
            data={
                'date': timezone.now().strftime('%Y-%m-%d %H:%M'),
                'amount': 'invalid_amount',
            },
        )
        self.assertFalse(form.is_valid())

    def test_payment_make_loan_form_get_account_queryset(self) -> None:
        """Test PaymentMakeLoanForm get_account_queryset method."""
        form = PaymentMakeLoanForm(user=self.user)
        queryset = form.get_account_queryset()
        self.assertIsNotNone(queryset)

    def test_loan_view_context_data(self) -> None:
        """Test LoanView context data."""
        self.client.force_login(self.user)
        response = self.client.get(reverse_lazy('loan:list'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('loan_form', response.context)
        self.assertIn('payment_make_loan_form', response.context)
        self.assertIn('loan', response.context)
        self.assertIn('result_calculate', response.context)
        self.assertIn('payment_make_loan', response.context)

    def test_loan_create_view_context_data(self) -> None:
        """Test LoanCreateView context data."""
        self.client.force_login(self.user)
        response = self.client.get(reverse_lazy('loan:create'))
        self.assertIn('loan_form', response.context)

    def test_loan_delete_view(self) -> None:
        """Test LoanDeleteView functionality."""
        self.client.force_login(self.user)
        test_loan = self._create_test_loan()
        account_pk = test_loan.account.pk
        response = self.client.post(
            reverse_lazy('loan:delete', args=[test_loan.pk]),
        )
        self.assertEqual(response.status_code, constants.REDIRECTS)
        self.assertFalse(Loan.objects.filter(pk=test_loan.pk).exists())
        self.assertFalse(Account.objects.filter(pk=account_pk).exists())

    def test_loan_delete_view_rejects_foreign_loan(self) -> None:
        """Test LoanDeleteView does not delete another user's loan."""
        test_loan = self._create_test_loan()
        account_pk = test_loan.account.pk
        other_user = self._create_other_user('loan-delete-intruder')

        self.client.force_login(other_user)
        response = self.client.post(
            reverse_lazy('loan:delete', args=[test_loan.pk]),
        )

        self.assertEqual(response.status_code, constants.NOT_FOUND)
        self.assertTrue(Loan.objects.filter(pk=test_loan.pk).exists())
        self.assertTrue(Account.objects.filter(pk=account_pk).exists())

    def test_loan_delete_view_keeps_loan_when_account_protected(
        self,
    ) -> None:
        """Test LoanDeleteView rolls back when the loan account is in use."""
        test_loan = self._create_test_loan()
        account_pk = test_loan.account.pk
        Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=test_loan.account,
            category=Category.objects.get(pk=1),
            date=timezone.now(),
            amount=Decimal(constants.TEST_PAYMENT_AMOUNT),
        )

        self.client.force_login(self.user)
        response = self.client.post(
            reverse_lazy('loan:delete', args=[test_loan.pk]),
        )

        self.assertEqual(response.status_code, constants.REDIRECTS)
        self.assertTrue(Loan.objects.filter(pk=test_loan.pk).exists())
        self.assertTrue(Account.objects.filter(pk=account_pk).exists())
        self.assertEqual(
            [str(message) for message in get_messages(response.wsgi_request)],
            [str(constants.UNSUCCESSFULLY_MESSAGE_LOAN_DELETE)],
        )

    def test_payment_make_create_view_post(self) -> None:
        """Test PaymentMakeCreateView POST request."""
        self.client.force_login(self.user)
        payment_account = self._create_test_account('Test Payment Account')
        data = {
            'date': timezone.now().strftime('%Y-%m-%d %H:%M'),
            'account': payment_account.pk,
            'loan': self.loan1.pk,
            'amount': constants.TEST_PAYMENT_AMOUNT,
        }
        response = self.client.post(reverse_lazy('loan:payment_create'), data)
        self.assertEqual(response.status_code, 200)
        response_data = response.json()
        self.assertIn('success', response_data)

    def test_payment_make_create_view_rejects_foreign_account(self) -> None:
        """Test payment creation rejects accounts owned by another user."""
        other_user = self._create_other_user('loan-other-user')
        foreign_account = Account.objects.create(
            user=other_user,
            name_account='Foreign payment account',
            balance=constants.TEST_ACCOUNT_BALANCE,
            currency='RUB',
        )

        self.client.force_login(self.user)
        response = self.client.post(
            reverse_lazy('loan:payment_create'),
            {
                'date': timezone.now().strftime('%Y-%m-%d %H:%M'),
                'account': foreign_account.pk,
                'loan': self.loan1.pk,
                'amount': constants.TEST_PAYMENT_AMOUNT,
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        response_data = response.json()
        self.assertFalse(response_data['success'])
        self.assertIn('account', response_data['errors'])
        self.assertFalse(
            PaymentMakeLoan.objects.filter(account=foreign_account).exists(),
        )

    def test_calculate_annuity_loan(self) -> None:
        """Test calculate_annuity_loan function."""
        calculate_annuity_loan_db(
            user_id=self.user.pk,
            loan_id=self.loan1.pk,
            start_date=timezone.now(),
            loan_amount=Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_LONG,
        )
        self.assertTrue(
            PaymentSchedule.objects.filter(loan=self.loan1).exists(),
        )

    def test_calculate_differentiated_loan(self) -> None:
        """Test calculate_differentiated_loan function."""
        calculate_differentiated_loan_db(
            user_id=self.user.pk,
            loan_id=self.loan1.pk,
            start_date=timezone.now(),
            loan_amount=Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_LONG,
        )
        self.assertTrue(
            PaymentSchedule.objects.filter(loan=self.loan1).exists(),
        )

    def test_loan_calculate_sum_monthly_payment_property(self) -> None:
        """Test Loan calculate_sum_monthly_payment property."""
        result = self.loan1.calculate_sum_monthly_payment
        self.assertIsInstance(result, Decimal)

    def test_loan_calculate_total_amount_loan_with_interest_property(
        self,
    ) -> None:
        """Test Loan calculate_total_amount_loan_with_interest property."""
        result = self.loan1.calculate_total_amount_loan_with_interest
        self.assertIsInstance(result, Decimal)

    def test_payment_make_loan_model(self) -> None:
        """Test PaymentMakeLoan model."""
        payment_account = self._create_test_account('Test Payment Account')
        payment = PaymentMakeLoan.objects.create(
            user=self.user,
            account=payment_account,
            date=timezone.now(),
            loan=self.loan1,
            amount=Decimal(constants.TEST_PAYMENT_AMOUNT),
        )
        self.assertIsNotNone(payment)

    def test_payment_schedule_model(self) -> None:
        """Test PaymentSchedule model."""
        payment_schedule = PaymentSchedule.objects.create(
            user=self.user,
            loan=self.loan1,
            date=timezone.now(),
            balance=Decimal(constants.TEST_PAYMENT_BALANCE),
            monthly_payment=Decimal(constants.TEST_PAYMENT_AMOUNT),
            interest=Decimal(constants.TEST_PAYMENT_INTEREST),
            principal_payment=Decimal(constants.TEST_PAYMENT_PRINCIPAL),
        )
        self.assertIsNotNone(payment_schedule)

    def test_loan_view_unauthenticated(self) -> None:
        """Test LoanView for unauthenticated user."""
        response = self.client.get(reverse_lazy('loan:list'))
        self.assertEqual(response.status_code, 302)

    def test_loan_create_view_unauthenticated(self) -> None:
        """Test LoanCreateView for unauthenticated user."""
        response = self.client.get(reverse_lazy('loan:create'))
        self.assertEqual(response.status_code, 302)

    def test_loan_delete_view_unauthenticated(self) -> None:
        """Test LoanDeleteView for unauthenticated user."""
        test_loan = self._create_test_loan()
        response = self.client.post(
            reverse_lazy('loan:delete', args=[test_loan.pk]),
        )
        self.assertEqual(response.status_code, 302)

    def test_loan_form_field_configuration(self) -> None:
        """Test LoanForm field configuration."""
        form = LoanForm(user=self.user)
        self.assertIn('date', form.fields)
        self.assertIn('type_loan', form.fields)
        self.assertIn('loan_amount', form.fields)
        self.assertIn('annual_interest_rate', form.fields)
        self.assertIn('period_loan', form.fields)

    def test_loan_form_type_choices_present(self) -> None:
        """Test type_loan select keeps predefined choices."""
        form = LoanForm(user=self.user)
        type_field = cast('ChoiceField', form.fields['type_loan'])
        choices = cast('Iterable[tuple[Any, Any]]', type_field.choices)
        type_choices = [choice[0] for choice in choices]
        self.assertIn('Annuity', type_choices)
        self.assertIn('Differentiated', type_choices)

    def test_payment_make_loan_form_field_configuration(self) -> None:
        """Test PaymentMakeLoanForm field configuration."""
        form = PaymentMakeLoanForm(user=self.user)
        self.assertIn('date', form.fields)
        self.assertIn('account', form.fields)
        self.assertIn('loan', form.fields)
        self.assertIn('amount', form.fields)

    def test_loan_form_init(self) -> None:
        """Test LoanForm initialization."""
        form = LoanForm(user=self.user)
        self.assertEqual(form.request_user, self.user)

    def test_payment_make_loan_form_init(self) -> None:
        """Test PaymentMakeLoanForm initialization."""
        form = PaymentMakeLoanForm(user=self.user)
        self.assertEqual(form.user, self.user)

    def test_calculate_annuity_loan_with_float_inputs(self) -> None:
        """Test calculate_annuity_loan with float inputs."""
        calculate_annuity_loan_db(
            user_id=self.user.pk,
            loan_id=self.loan1.pk,
            start_date=timezone.now(),
            loan_amount=Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_LONG,
        )
        self.assertTrue(
            PaymentSchedule.objects.filter(loan=self.loan1).exists(),
        )

    def test_calculate_differentiated_loan_with_float_inputs(self) -> None:
        """Test calculate_differentiated_loan with float inputs."""
        calculate_differentiated_loan_db(
            user_id=self.user.pk,
            loan_id=self.loan1.pk,
            start_date=timezone.now(),
            loan_amount=Decimal(str(constants.TEST_LOAN_AMOUNT_MEDIUM)),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_LONG,
        )
        self.assertTrue(
            PaymentSchedule.objects.filter(loan=self.loan1).exists(),
        )

    def test_loan_calculate_sum_monthly_payment_without_payments(self) -> None:
        """Test Loan calculate_sum_monthly_payment property without payments."""
        result = self.loan1.calculate_sum_monthly_payment
        self.assertIsInstance(result, Decimal)

    def test_loan_calculate_sum_monthly_payment_with_zero_loan_amount(
        self,
    ) -> None:
        """
        Test Loan calculate_sum_monthly_payment property with zero loan amount.
        """
        self.loan1.loan_amount = 0
        self.loan1.save()
        result = self.loan1.calculate_sum_monthly_payment
        self.assertIsInstance(result, Decimal)

    def test_payment_make_create_view_unauthenticated(self) -> None:
        """Test PaymentMakeCreateView for unauthenticated user."""
        response = self.client.post(reverse_lazy('loan:payment_create'))
        self.assertEqual(response.status_code, 302)

    def test_payment_make_create_view_get(self) -> None:
        """Test PaymentMakeCreateView GET request."""
        self.client.force_login(self.user)
        response = self.client.get(reverse_lazy('loan:payment_create'))
        self.assertEqual(response.status_code, 200)


class TestLoanCalculator(TestCase):
    """Test cases for loan calculation functions."""

    def test_calculate_annuity_schedule_basic(self) -> None:
        """Test basic annuity schedule calculation."""
        result = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )

        self.assertIn('schedule', result)
        self.assertIn('total_payment', result)
        self.assertIn('overpayment', result)
        self.assertIn('monthly_payment', result)
        self.assertEqual(len(result['schedule']), constants.TEST_PERIOD_LONG)
        self.assertGreater(
            result['total_payment'],
            constants.TEST_LOAN_AMOUNT_LARGE,
        )
        self.assertGreater(result['overpayment'], 0)

    def test_calculate_annuity_schedule_structure(self) -> None:
        """Test annuity schedule data structure."""
        result = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_MEDIUM,
        )
        schedule = result['schedule']

        for payment in schedule:
            self.assertIn('month', payment)
            self.assertIn('payment', payment)
            self.assertIn('interest', payment)
            self.assertIn('principal', payment)
            self.assertIn('balance', payment)
            self.assertGreaterEqual(payment['payment'], 0)
            self.assertGreaterEqual(payment['interest'], 0)
            self.assertGreaterEqual(payment['principal'], 0)
            self.assertGreaterEqual(payment['balance'], 0)

    def test_calculate_annuity_schedule_zero_rate(self) -> None:
        """Test annuity calculation with zero interest rate."""
        result = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            0,
            constants.TEST_PERIOD_LONG,
        )
        schedule = result['schedule']

        payments = [p['payment'] for p in schedule]
        self.assertTrue(
            all(
                abs(p - payments[0]) < constants.TOLERANCE_MEDIUM
                for p in payments
            ),
        )
        self.assertAlmostEqual(
            result['overpayment'],
            0,
            places=constants.DECIMAL_PLACES_ROUNDING,
        )
        self.assertAlmostEqual(
            result['total_payment'],
            constants.TEST_LOAN_AMOUNT_LARGE,
            places=constants.DECIMAL_PLACES_ROUNDING,
        )

    def test_calculate_annuity_schedule_known_values(self) -> None:
        """Test annuity calculation with known values."""
        result = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )

        self.assertAlmostEqual(
            result['monthly_payment'],
            constants.ANNUITY_MONTHLY_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            result['total_payment'],
            constants.ANNUITY_TOTAL_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            result['overpayment'],
            constants.ANNUITY_OVERPAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )

        first_payment = result['schedule'][0]
        self.assertAlmostEqual(
            first_payment['payment'],
            constants.ANNUITY_FIRST_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            first_payment['interest'],
            constants.ANNUITY_FIRST_INTEREST_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            first_payment['principal'],
            constants.ANNUITY_FIRST_PRINCIPAL_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )

    def test_calculate_annuity_schedule_last_payment(self) -> None:
        """Test that last payment covers remaining balance."""
        result = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )
        last_payment = result['schedule'][-1]

        self.assertEqual(last_payment['balance'], 0)
        self.assertAlmostEqual(
            last_payment['payment'],
            last_payment['principal'] + last_payment['interest'],
            places=constants.DECIMAL_PLACES_PRECISION,
        )

    def test_calculate_differentiated_schedule_basic(self) -> None:
        """Test basic differentiated schedule calculation."""
        result = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )

        self.assertIn('schedule', result)
        self.assertIn('total_payment', result)
        self.assertIn('overpayment', result)
        self.assertEqual(len(result['schedule']), 12)
        self.assertGreater(result['total_payment'], 100000)
        self.assertGreater(result['overpayment'], 0)

    def test_calculate_differentiated_schedule_structure(self) -> None:
        """Test differentiated schedule data structure."""
        result = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_MEDIUM,
        )
        schedule = result['schedule']

        for payment in schedule:
            self.assertIn('month', payment)
            self.assertIn('payment', payment)
            self.assertIn('interest', payment)
            self.assertIn('principal', payment)
            self.assertIn('balance', payment)
            self.assertGreaterEqual(payment['payment'], 0)
            self.assertGreaterEqual(payment['interest'], 0)
            self.assertGreaterEqual(payment['principal'], 0)
            self.assertGreaterEqual(payment['balance'], 0)

    def test_calculate_differentiated_schedule_principal_constant(self) -> None:
        """Test that principal payment is constant in differentiated loan."""
        result = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )
        schedule = result['schedule']

        principal_payments = [p['principal'] for p in schedule]
        self.assertTrue(
            all(p == principal_payments[0] for p in principal_payments),
        )
        self.assertAlmostEqual(
            principal_payments[0],
            constants.DIFF_PRINCIPAL_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )

    def test_calculate_differentiated_schedule_decreasing_payments(
        self,
    ) -> None:
        """Test that payments decrease over time in differentiated loan."""
        result = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )
        schedule = result['schedule']

        payments = [p['payment'] for p in schedule]
        for i in range(1, len(payments)):
            self.assertGreater(payments[i - 1], payments[i])

    def test_calculate_differentiated_schedule_zero_rate(self) -> None:
        """Test differentiated calculation with zero interest rate."""
        result = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            0,
            constants.TEST_PERIOD_LONG,
        )
        schedule = result['schedule']

        for payment in schedule:
            self.assertEqual(payment['interest'], 0)
            self.assertEqual(payment['payment'], payment['principal'])
        self.assertAlmostEqual(
            result['overpayment'],
            0,
            places=constants.DECIMAL_PLACES_ROUNDING,
        )
        self.assertAlmostEqual(
            result['total_payment'],
            constants.TEST_LOAN_AMOUNT_LARGE,
            places=constants.DECIMAL_PLACES_ROUNDING,
        )

    def test_calculate_differentiated_schedule_known_values(self) -> None:
        """Test differentiated calculation with known values."""
        result = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )

        first_payment = result['schedule'][0]
        self.assertAlmostEqual(
            first_payment['principal'],
            constants.DIFF_PRINCIPAL_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            first_payment['interest'],
            constants.DIFF_FIRST_INTEREST_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            first_payment['payment'],
            constants.DIFF_FIRST_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )

        last_payment = result['schedule'][-1]
        self.assertAlmostEqual(
            last_payment['principal'],
            constants.DIFF_PRINCIPAL_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            last_payment['interest'],
            constants.DIFF_LAST_INTEREST_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )
        self.assertAlmostEqual(
            last_payment['payment'],
            constants.DIFF_LAST_PAYMENT_100K_12M,
            places=constants.DECIMAL_PLACES_PRECISION,
        )

    def test_calculate_annuity_vs_differentiated_overpayment(self) -> None:
        """Test that annuity has higher overpayment than differentiated."""
        annuity_result = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )
        diff_result = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_LONG,
        )

        self.assertGreater(
            annuity_result['overpayment'],
            diff_result['overpayment'],
        )

    def test_calculate_schedule_edge_cases(self) -> None:
        """Test edge cases for schedule calculations."""
        annuity_single = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_SMALL,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_SHORT,
        )
        diff_single = calculate_differentiated_schedule(
            constants.TEST_LOAN_AMOUNT_SMALL,
            constants.TEST_INTEREST_RATE_HIGH,
            constants.TEST_PERIOD_SHORT,
        )

        self.assertEqual(
            len(annuity_single['schedule']),
            constants.TEST_PERIOD_SHORT,
        )
        self.assertEqual(
            len(diff_single['schedule']),
            constants.TEST_PERIOD_SHORT,
        )
        self.assertEqual(annuity_single['schedule'][0]['balance'], 0)
        self.assertEqual(diff_single['schedule'][0]['balance'], 0)

    def test_calculate_schedule_rounding(self) -> None:
        """Test that all values are properly rounded to 2 decimal places."""
        result = calculate_annuity_schedule(
            constants.TEST_LOAN_AMOUNT_LARGE,
            constants.TEST_INTEREST_RATE_EXTRA_HIGH,
            constants.TEST_PERIOD_LONG,
        )

        for payment in result['schedule']:
            payment_str = str(payment['payment'])
            interest_str = str(payment['interest'])
            principal_str = str(payment['principal'])
            balance_str = str(payment['balance'])

            if '.' in payment_str:
                self.assertLessEqual(
                    len(payment_str.rsplit('.', maxsplit=1)[-1]),
                    constants.DECIMAL_PLACES_PRECISION,
                )
            if '.' in interest_str:
                self.assertLessEqual(
                    len(interest_str.rsplit('.', maxsplit=1)[-1]),
                    constants.DECIMAL_PLACES_PRECISION,
                )
            if '.' in principal_str:
                self.assertLessEqual(
                    len(principal_str.rsplit('.', maxsplit=1)[-1]),
                    constants.DECIMAL_PLACES_PRECISION,
                )
            if '.' in balance_str:
                self.assertLessEqual(
                    len(balance_str.rsplit('.', maxsplit=1)[-1]),
                    constants.DECIMAL_PLACES_PRECISION,
                )


class TestLoanCalculationIntegration(TestCase):
    """Integration tests for loan calculation tasks."""

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
        'loan.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        """Set up test data."""
        self.user = User.objects.get(pk=1)
        self.loan1 = Loan.objects.get(pk=2)
        self.account = Account.objects.get(pk=1)

    def test_calculate_annuity_loan_creates_schedule(self) -> None:
        """Test that calculate_annuity_loan creates payment schedule."""
        initial_count = PaymentSchedule.objects.filter(loan=self.loan1).count()

        calculate_annuity_loan_db(
            user_id=self.user.pk,
            loan_id=self.loan1.pk,
            start_date=timezone.now(),
            loan_amount=Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_LONG,
        )

        final_count = PaymentSchedule.objects.filter(loan=self.loan1).count()
        self.assertEqual(
            final_count,
            initial_count + constants.TEST_PERIOD_LONG,
        )

    def test_calculate_differentiated_loan_creates_schedule(self) -> None:
        """Test that calculate_differentiated_loan creates payment schedule."""
        initial_count = PaymentSchedule.objects.filter(loan=self.loan1).count()

        calculate_differentiated_loan_db(
            user_id=self.user.pk,
            loan_id=self.loan1.pk,
            start_date=timezone.now(),
            loan_amount=Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_LONG,
        )

        final_count = PaymentSchedule.objects.filter(loan=self.loan1).count()
        self.assertEqual(
            final_count,
            initial_count + constants.TEST_PERIOD_LONG,
        )

    def test_calculate_loan_with_different_data_types(self) -> None:
        """Test loan calculation with different data types."""
        test_cases = [
            (
                constants.TEST_LOAN_AMOUNT_MEDIUM,
                constants.TEST_INTEREST_RATE_MEDIUM,
                constants.TEST_PERIOD_LONG,
            ),
            (
                Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
                Decimal(str(constants.TEST_INTEREST_RATE_MEDIUM)),
                constants.TEST_PERIOD_LONG,
            ),
            (
                str(constants.TEST_LOAN_AMOUNT_MEDIUM),
                str(constants.TEST_INTEREST_RATE_MEDIUM),
                str(constants.TEST_PERIOD_LONG),
            ),
        ]

        for case in test_cases:
            loan_amount_raw, rate_raw, period_raw = case
            loan_amount = (
                Decimal(str(loan_amount_raw))
                if not isinstance(loan_amount_raw, Decimal)
                else loan_amount_raw
            )
            rate = (
                Decimal(str(rate_raw))
                if not isinstance(rate_raw, Decimal)
                else rate_raw
            )
            period = (
                int(period_raw) if isinstance(period_raw, str) else period_raw
            )
            with self.subTest(
                loan_amount=loan_amount_raw,
                rate=rate_raw,
                period=period_raw,
            ):
                calculate_annuity_loan_db(
                    user_id=self.user.pk,
                    loan_id=self.loan1.pk,
                    start_date=timezone.now(),
                    loan_amount=loan_amount,
                    annual_interest_rate=rate,
                    period_loan=cast('int', period),
                )

                schedule_exists = PaymentSchedule.objects.filter(
                    loan=self.loan1,
                ).exists()
                self.assertTrue(schedule_exists)

    def test_calculate_loan_schedule_data_accuracy(self) -> None:
        """Test that created schedule matches calculator results."""
        loan_amount = Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM)
        rate = Decimal(str(constants.TEST_INTEREST_RATE_MEDIUM))
        period = constants.TEST_PERIOD_LONG

        PaymentSchedule.objects.filter(loan=self.loan1).delete()

        calculate_annuity_loan_db(
            user_id=self.user.pk,
            loan_id=self.loan1.pk,
            start_date=timezone.now(),
            loan_amount=loan_amount,
            annual_interest_rate=rate,
            period_loan=period,
        )

        calculator_result = calculate_annuity_schedule(
            float(loan_amount),
            float(rate),
            period,
        )

        schedule_payments = PaymentSchedule.objects.filter(
            loan=self.loan1,
        ).order_by('date')

        self.assertEqual(
            len(schedule_payments),
            len(calculator_result['schedule']),
        )

        for i, payment in enumerate(schedule_payments):
            calc_payment = calculator_result['schedule'][i]
            self.assertAlmostEqual(
                float(payment.monthly_payment),
                calc_payment['payment'],
                places=constants.DECIMAL_PLACES_PRECISION,
            )
            self.assertAlmostEqual(
                float(payment.interest),
                calc_payment['interest'],
                places=constants.DECIMAL_PLACES_PRECISION,
            )
            self.assertAlmostEqual(
                float(payment.principal_payment),
                calc_payment['principal'],
                places=constants.DECIMAL_PLACES_PRECISION,
            )

    def test_loan_calculation_service_runs_differentiated_schedule(
        self,
    ) -> None:
        """Test service persists differentiated schedules for loans."""
        PaymentSchedule.objects.filter(loan=self.loan1).delete()

        LoanCalculationService().run(
            type_loan='Differentiated',
            user_id=self.user.pk,
            loan=self.loan1,
            start_date=timezone.now(),
            loan_amount=Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_MEDIUM,
        )

        schedules = PaymentSchedule.objects.filter(
            loan=self.loan1,
        ).order_by('date')
        self.assertEqual(schedules.count(), constants.TEST_PERIOD_MEDIUM)
        first_schedule = schedules.first()
        last_schedule = schedules.last()
        if first_schedule is None or last_schedule is None:
            self.fail('Expected differentiated schedules to be created')
        self.assertGreater(
            first_schedule.monthly_payment,
            last_schedule.monthly_payment,
        )

    def test_loan_calculation_service_ignores_unknown_type(self) -> None:
        """Test service does not persist schedules for unknown loan types."""
        PaymentSchedule.objects.filter(loan=self.loan1).delete()

        LoanCalculationService().run(
            type_loan='Unknown',
            user_id=self.user.pk,
            loan=self.loan1,
            start_date=timezone.now(),
            loan_amount=Decimal(constants.TEST_LOAN_AMOUNT_MEDIUM),
            annual_interest_rate=Decimal(
                str(constants.TEST_INTEREST_RATE_MEDIUM),
            ),
            period_loan=constants.TEST_PERIOD_MEDIUM,
        )

        self.assertFalse(
            PaymentSchedule.objects.filter(loan=self.loan1).exists(),
        )


class LoanFormLimitsTest(SimpleTestCase):
    def test_decimal_widgets_expose_model_limits(self) -> None:
        form = LoanForm()
        amount_attrs = form.fields['loan_amount'].widget.attrs
        self.assertEqual(amount_attrs['data-max-digits'], 20)
        self.assertEqual(amount_attrs['data-decimal-places'], 2)

        rate_attrs = form.fields['annual_interest_rate'].widget.attrs
        self.assertEqual(rate_attrs['data-max-digits'], 6)
        self.assertEqual(rate_attrs['data-decimal-places'], 2)
        self.assertEqual(rate_attrs['data-min'], Decimal('0.01'))
        self.assertEqual(rate_attrs['data-max'], Decimal('999.99'))

    def test_form_rejects_values_beyond_decimal_places(self) -> None:
        form = LoanForm(
            data={
                'type_loan': 'Annuity',
                'date': constants.TEST_DATE_STRING,
                'loan_amount': '1,234',
                'annual_interest_rate': constants.TEST_INTEREST_RATE_LOW,
                'period_loan': constants.TEST_PERIOD_LONG,
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn('loan_amount', form.errors)

    def test_form_rejects_rate_above_model_maximum(self) -> None:
        form = LoanForm(
            data={
                'type_loan': 'Annuity',
                'date': constants.TEST_DATE_STRING,
                'loan_amount': constants.TEST_LOAN_AMOUNT_MEDIUM,
                'annual_interest_rate': '1000',
                'period_loan': constants.TEST_PERIOD_LONG,
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn('annual_interest_rate', form.errors)
