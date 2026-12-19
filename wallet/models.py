import uuid
from django.db import models
from paymentapp.models import BuyerWallet,VendorWallet
from django.contrib.auth import get_user_model

User = get_user_model()

PAYMENT_STATUS = [
    ("PENDING","pending"),
    ("COMPLETED","completed"),
    ("FAILED","failed"),
]

ESCROW_STATUS = [
    ("HELD","held"),
    ("RELEASED","released"),
    ("REFUNDED","refunded")
]

WITHDRAWAL_STATUS = [
    ("PENDING", "pending"),
    ("PROCESSING", "processing"),
    ("COMPLETED", "completed"),
    ("FAILED", "failed"),
]

class TopUpMOdel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    buyer = models.ForeignKey(BuyerWallet,on_delete=models.CASCADE,null=True, related_name="topup_wallet")
    vendor = models.ForeignKey(VendorWallet,on_delete=models.CASCADE,null=True, related_name="vendor_topup_wallet")
    amount=models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=10,choices=PAYMENT_STATUS,default="PENDING")
    transaction_type = models.CharField(max_length=10, default="TOPUP")
    reference = models.CharField(max_length=36, unique=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

class EscrowWallet(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField('orders.Order', on_delete=models.CASCADE, related_name='escrow')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    held_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=ESCROW_STATUS, default="HELD")

    def __str__(self):
        return f"Escrow for Order {self.order.id} - Status: {self.status}"


class PayoutAccount(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vendor = models.OneToOneField(
        VendorWallet,
        on_delete=models.CASCADE,
        related_name="payout_account",
    )
    bank_code = models.CharField(max_length=20)
    bank_name = models.CharField(max_length=150, blank=True, default="")
    account_number = models.CharField(max_length=20)
    account_name = models.CharField(max_length=150)
    recipient_code = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.account_name} - {self.account_number} ({self.bank_name or self.bank_code})"


class WithdrawalRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vendor = models.ForeignKey(
        VendorWallet,
        on_delete=models.CASCADE,
        related_name="withdrawals",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.CharField(max_length=64, unique=True)
    status = models.CharField(
        max_length=12,
        choices=WITHDRAWAL_STATUS,
        default="PENDING",
    )
    # Snapshot of the destination at the time of the withdrawal
    bank_code = models.CharField(max_length=20)
    bank_name = models.CharField(max_length=150, blank=True, default="")
    account_number = models.CharField(max_length=20)
    account_name = models.CharField(max_length=150)
    recipient_code = models.CharField(max_length=100, blank=True, default="")
    transfer_code = models.CharField(max_length=100, blank=True, default="")
    idempotency_key = models.CharField(max_length=100, null=True, blank=True)
    otp_required = models.BooleanField(default=False)
    failure_reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["vendor", "idempotency_key"],
                condition=models.Q(idempotency_key__isnull=False),
                name="unique_vendor_withdrawal_idempotency_key",
            )
        ]

    def __str__(self):
        return f"{self.reference} - NGN {self.amount} ({self.status})"