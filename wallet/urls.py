from django.urls import path
from .views import *

urlpatterns = [
    path("topup",TopUpWAlletView.as_view(),name="topupwalllet"),
    path("verify-topup/<str:reference>",VerifyTopupView.as_view(),name="verify-topup"),
    path('getbalance/', GetWalletBalanceView.as_view(), name="balance"),
    path('history/', WalletHistoryView.as_view(), name="history"),
    path("banks/", BankListView.as_view(), name="banks"),
    path("bank-account/", PayoutAccountView.as_view(), name="payout-account"),
    path("withdraw/", WithdrawView.as_view(), name="withdraw"),
    path("withdraw/finalize/", FinalizeWithdrawView.as_view(), name="withdraw-finalize"),
    path("withdraw/verify/<str:reference>/", VerifyWithdrawView.as_view(), name="withdraw-verify"),
    path("withdrawals/", WithdrawalListView.as_view(), name="withdrawals"),
    path("paystack/webhook/", PaystackWebhookView.as_view(), name="paystack-webhook"),
]