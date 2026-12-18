from rest_framework import serializers
from .models import (
    BuyerWallet,
    VendorWallet,
    TopUpMOdel,
    PayoutAccount,
    WithdrawalRequest,
)


class BuyerWalletSerializer(serializers.ModelSerializer):
    class Meta:
        model=BuyerWallet
        fields="__all__"

class VendorWalletSerializer(serializers.ModelSerializer):
    class Meta:
        model=VendorWallet
        fields="__all__"

class TopUpSerializer(serializers.ModelSerializer):
    class Meta:
        model = TopUpMOdel
        fields = ["id", "amount", "status", "transaction_type", "reference"]


class BankAccountSerializer(serializers.Serializer):
    bank_code = serializers.CharField(max_length=20)
    account_number = serializers.CharField(max_length=20)
    bank_name = serializers.CharField(
        max_length=150, required=False, allow_blank=True, default=""
    )


class PayoutAccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayoutAccount
        fields = [
            "id",
            "bank_code",
            "bank_name",
            "account_number",
            "account_name",
            "recipient_code",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class WithdrawSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    idempotency_key = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default=""
    )


class WithdrawFinalizeSerializer(serializers.Serializer):
    reference = serializers.CharField(max_length=64)
    otp = serializers.CharField(max_length=12)


class WithdrawalRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = WithdrawalRequest
        fields = [
            "id",
            "amount",
            "reference",
            "status",
            "bank_code",
            "bank_name",
            "account_number",
            "account_name",
            "recipient_code",
            "transfer_code",
            "idempotency_key",
            "otp_required",
            "failure_reason",
            "created_at",
            "updated_at",
            "completed_at",
        ]
        read_only_fields = fields