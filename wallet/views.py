from django.shortcuts import render
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
import json
import uuid
import requests
from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from paymentapp.models import BuyerWallet, VendorWallet, Transaction
from paymentapp.serializers import BuyerWalletSerializer, VendorWalletSerializer, TransactionSerializer
from .models import TopUpMOdel, PayoutAccount, WithdrawalRequest
from .serializers import (
    TopUpSerializer,
    BankAccountSerializer,
    PayoutAccountSerializer,
    WithdrawSerializer,
    WithdrawFinalizeSerializer,
    WithdrawalRequestSerializer,
)
from . import paystack
from rest_framework import serializers as drf_serializers
from rest_framework.permissions import IsAuthenticated, AllowAny
from drf_spectacular.utils import extend_schema, inline_serializer, OpenApiParameter


MIN_WITHDRAWAL_AMOUNT = Decimal("100.00")
DUPLICATE_WITHDRAWAL_WINDOW_SECONDS = 10


class TopUpWAlletView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self,request):
        user = request.user
        amount = request.data.get("amount")
        callback_url = request.data.get("callback_url")
        
        try:
            amount = int(amount)
        except (ValueError, TypeError):
            return Response({"error": "Invalid amount"})

        if not amount or amount <=0:
            return Response({"error": "Invalid amount"})
        

        try:
            if request.user.role == 'vendor':
                wallet = VendorWallet.objects.get(vendor=user)
            else:
                wallet = BuyerWallet.objects.get(user=user)
        except (BuyerWallet.DoesNotExist, VendorWallet.DoesNotExist):
            return Response({"error": "Wallet not found."}, status=status.HTTP_404_NOT_FOUND)
        
        reference = str(uuid.uuid4()).replace("-", "")[:12]
        headers ={
            "Authorization":f"Bearer {settings.PAYSTACK_SECRET_KEY}",
            "Content-Type":"application/json"
        }

        data={
            "email":user.email,
            "amount":amount*100,
            "reference":reference,
            "metadata":{"wallet_top_up":True}
        }
        if callback_url:
            data["callback_url"] = callback_url

        res = requests.post("https://api.paystack.co/transaction/initialize",json=data,headers=headers)

        res_data= res.json()

        if res_data["status"] or res_data["data"]["status"]=="success":
            # Ensure we persist the generated reference so the DB unique constraint
            # is respected and later verification can look up the transaction.
            try:
                if request.user.role == 'vendor':
                    TopUpMOdel.objects.create(
                        vendor=wallet,
                        amount=amount,
                        status="PENDING",
                        transaction_type="TOPUP",
                        reference=reference,
                    )
                else:
                    TopUpMOdel.objects.create(
                        buyer=wallet,
                        amount=amount,
                        status="PENDING",
                        transaction_type="TOPUP",
                        reference=reference,
                    )
            except Exception:
                # If a rare collision or DB error occurs, generate a fresh reference
                # and attempt a single retry to avoid IntegrityError on empty/duplicate refs.
                reference = str(uuid.uuid4()).replace("-", "")[:12]
                TopUpMOdel.objects.create(
                    buyer=wallet,
                    amount=amount,
                    status="PENDING",
                    transaction_type="TOPUP",
                    reference=reference,
                )

            return Response({
                "message":"TOPUP initialize successfully","details":res_data
            },status=status.HTTP_200_OK)
        return Response({"error":"Failed to initialize top-up","detail": res_data},status=status.HTTP_400_BAD_REQUEST)
    

def _topup_wallet(topup):
    if topup.buyer_id:
        return BuyerWallet.objects.filter(pk=topup.buyer_id).first()
    if topup.vendor_id:
        return VendorWallet.objects.filter(pk=topup.vendor_id).first()
    return None


def _topup_amount_matches(topup, data):
    try:
        paid_kobo = int(data.get("amount"))
    except (TypeError, ValueError):
        return False
    expected_kobo = int(
        (Decimal(topup.amount) * Decimal("100")).to_integral_value()
    )
    return paid_kobo == expected_kobo


def _complete_topup(topup):
    """Credit the wallet for a successful top-up exactly once."""
    with transaction.atomic():
        locked = TopUpMOdel.objects.select_for_update().get(pk=topup.pk)
        if locked.status == "COMPLETED":
            wallet = _topup_wallet(locked)
            return locked, (wallet.balance if wallet else Decimal("0.00")), False

        if locked.buyer_id:
            wallet_model = BuyerWallet
            wallet_id = locked.buyer_id
        elif locked.vendor_id:
            wallet_model = VendorWallet
            wallet_id = locked.vendor_id
        else:
            raise ValueError("Top-up has no wallet attached.")

        wallet_model.objects.filter(pk=wallet_id).update(
            balance=F("balance") + locked.amount
        )
        locked.status = "COMPLETED"
        locked.save(update_fields=["status"])
        wallet = wallet_model.objects.get(pk=wallet_id)
        return locked, wallet.balance, True


def _mark_topup_failed(topup):
    with transaction.atomic():
        locked = TopUpMOdel.objects.select_for_update().get(pk=topup.pk)
        if locked.status == "PENDING":
            locked.status = "FAILED"
            locked.save(update_fields=["status"])
        return locked


class VerifyTopupView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, reference):
        user = request.user
        topup = TopUpMOdel.objects.filter(reference=reference).first()
        if not topup:
            return Response(
                {"error": "Top-up transaction not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        owner = None
        if topup.buyer_id:
            owner = topup.buyer.user
        elif topup.vendor_id:
            owner = topup.vendor.vendor
        if owner != user:
            return Response(
                {"error": "You are not authorized to verify this transaction."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if topup.status == "COMPLETED":
            wallet = _topup_wallet(topup)
            return Response(
                {
                    "message": "Top-up already processed.",
                    "wallet_balance": float(wallet.balance) if wallet else None,
                },
                status=status.HTTP_200_OK,
            )

        headers = {
            "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
            "Content-Type": "application/json",
        }
        try:
            res = requests.get(
                f"https://api.paystack.co/transaction/verify/{reference}",
                headers=headers,
                timeout=30,
            )
            res_data = res.json()
        except (requests.RequestException, ValueError):
            return Response(
                {"error": "Could not reach the payment provider. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if not res_data.get("status"):
            return Response(
                {"error": "Failed to verify top-up."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = res_data.get("data") or {}
        payment_status = (data.get("status") or "").lower()

        if payment_status != "success":
            if payment_status in ("failed", "abandoned", "reversed", "cancelled"):
                _mark_topup_failed(topup)
            return Response(
                {
                    "error": "Payment was not successful.",
                    "payment_status": payment_status or "unknown",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if data.get("reference") and data["reference"] != reference:
            return Response(
                {"error": "Payment reference mismatch."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not _topup_amount_matches(topup, data):
            return Response(
                {"error": "Payment amount does not match the top-up amount."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if data.get("currency") and str(data["currency"]).upper() != "NGN":
            return Response(
                {"error": "Unsupported payment currency."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        topup, wallet_balance, credited = _complete_topup(topup)
        return Response(
            {
                "message": (
                    "Top-up completed."
                    if credited
                    else "Top-up already processed."
                ),
                "wallet_balance": float(wallet_balance),
                "data": res_data,
            },
            status=status.HTTP_200_OK,
        )


class GetWalletBalanceView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request):
        user = request.user
        try:
            if user.role == 'vendor':
                data = VendorWallet.objects.get(vendor=request.user)
                serializer = VendorWalletSerializer(data)
            else:
                data = BuyerWallet.objects.get(user=request.user)
                serializer = BuyerWalletSerializer(data)
            print(serializer.data)
            return Response(serializer.data)
        except (VendorWallet.DoesNotExist, BuyerWallet.DoesNotExist):
            return Response({"error": "Wallet not found"}, status=status.HTTP_404_NOT_FOUND)


class WalletHistoryView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        
        # Get Purchases (Transactions)
        if user.role == 'vendor':
            purchases = Transaction.objects.filter(vendor__vendor=user, status='COMPLETED').order_by('-timestamp')
            topups = TopUpMOdel.objects.filter(vendor__vendor=user, status='COMPLETED').order_by('-created_at')
        else:
            purchases = Transaction.objects.filter(buyer__user=user, status='COMPLETED').order_by('-timestamp')
            topups = TopUpMOdel.objects.filter(buyer__user=user, status='COMPLETED').order_by('-created_at')
            
        purchase_data = TransactionSerializer(purchases, many=True).data
        topup_data = TopUpSerializer(topups, many=True).data
        
        # Add labels to distinguish
        for p in purchase_data:
            p['history_type'] = 'PURCHASE'
            p['date'] = p['timestamp']
            p['type'] = 'debit'
            p['amount'] = float(p['amount'])
            
        for t in topup_data:
            t['history_type'] = 'TOPUP'
            t['date'] = t.get('created_at', None) # If we don't have created_at yet legacy data might be problematic
            t['type'] = 'credit'
            t['amount'] = float(t['amount'])
            t['description'] = 'Wallet Top-up'

        # Combine and sort by date
        history = purchase_data + topup_data
        history.sort(key=lambda x: x.get('date') or '', reverse=True)
        
        return Response(history)


def _get_vendor_wallet(user):
    return VendorWallet.objects.filter(vendor=user).first()


def _mark_completed(withdrawal):
    with transaction.atomic():
        w = WithdrawalRequest.objects.select_for_update().get(pk=withdrawal.pk)
        if w.status == "FAILED":
            return w
        if w.status != "COMPLETED":
            w.status = "COMPLETED"
            w.completed_at = timezone.now()
            w.otp_required = False
            w.failure_reason = ""
            w.save()
        return w


def _fail_and_refund(withdrawal, reason, allow_completed=False):
    reason = (reason or "Withdrawal failed.").strip() or "Withdrawal failed."
    with transaction.atomic():
        w = WithdrawalRequest.objects.select_for_update().get(pk=withdrawal.pk)
        if w.status == "FAILED":
            return w
        if w.status == "COMPLETED" and not allow_completed:
            return w
        VendorWallet.objects.filter(pk=w.vendor_id).update(
            balance=F("balance") + w.amount
        )
        w.status = "FAILED"
        w.otp_required = False
        w.failure_reason = reason[:1000]
        w.save()
        return w


def _existing_withdrawal_response(withdrawal):
    if withdrawal.status == "COMPLETED":
        return Response(
            {
                "message": "Withdrawal completed successfully.",
                "reference": withdrawal.reference,
                "status": withdrawal.status,
                "amount": str(withdrawal.amount),
                "transfer_code": withdrawal.transfer_code,
                "completed_at": withdrawal.completed_at,
            },
            status=status.HTTP_200_OK,
        )
    if withdrawal.status == "FAILED":
        return Response(
            {
                "error": f"Withdrawal failed: {withdrawal.failure_reason}",
                "reference": withdrawal.reference,
                "status": withdrawal.status,
                "amount": str(withdrawal.amount),
            },
            status=status.HTTP_400_BAD_REQUEST,
        )
    if withdrawal.otp_required:
        return Response(
            {
                "message": (
                    "Transfer requires OTP verification. Call "
                    "/wallet/withdraw/finalize/ with reference and otp."
                ),
                "requires_otp": True,
                "reference": withdrawal.reference,
                "status": withdrawal.status,
                "transfer_code": withdrawal.transfer_code,
                "amount": str(withdrawal.amount),
            },
            status=status.HTTP_200_OK,
        )
    return Response(
        {
            "message": "Withdrawal is processing.",
            "requires_otp": False,
            "reference": withdrawal.reference,
            "status": withdrawal.status,
            "transfer_code": withdrawal.transfer_code,
            "amount": str(withdrawal.amount),
        },
        status=status.HTTP_202_ACCEPTED,
    )


def _apply_transfer_result(withdrawal, data):
    data = data or {}
    transfer_code = data.get("transfer_code") or ""
    if transfer_code and withdrawal.transfer_code != transfer_code:
        WithdrawalRequest.objects.filter(pk=withdrawal.pk).update(
            transfer_code=transfer_code
        )
        withdrawal.transfer_code = transfer_code

    transfer_status = (data.get("status") or "").lower()
    if transfer_status == "success":
        w = _mark_completed(withdrawal)
        return Response(
            {
                "message": "Withdrawal completed successfully.",
                "reference": w.reference,
                "status": w.status,
                "amount": str(w.amount),
                "transfer_code": w.transfer_code,
                "completed_at": w.completed_at,
            },
            status=status.HTTP_200_OK,
        )
    if transfer_status in ("failed", "abandoned", "reversed"):
        reason = (
            data.get("reason")
            or data.get("gateway_response")
            or f"Transfer {transfer_status}."
        )
        w = _fail_and_refund(
            withdrawal,
            reason,
            allow_completed=(transfer_status == "reversed"),
        )
        return Response(
            {
                "error": f"Withdrawal failed: {w.failure_reason}",
                "reference": w.reference,
                "status": w.status,
                "amount": str(w.amount),
            },
            status=status.HTTP_400_BAD_REQUEST,
        )
    if transfer_status == "otp":
        WithdrawalRequest.objects.filter(pk=withdrawal.pk).update(otp_required=True)
        withdrawal.otp_required = True
        return Response(
            {
                "message": (
                    "Transfer requires OTP verification. Call "
                    "/wallet/withdraw/finalize/ with reference and otp."
                ),
                "requires_otp": True,
                "reference": withdrawal.reference,
                "status": withdrawal.status,
                "transfer_code": withdrawal.transfer_code,
                "amount": str(withdrawal.amount),
            },
            status=status.HTTP_200_OK,
        )
    return Response(
        {
            "message": "Withdrawal is processing.",
            "requires_otp": False,
            "reference": withdrawal.reference,
            "status": withdrawal.status,
            "transfer_code": withdrawal.transfer_code,
            "amount": str(withdrawal.amount),
        },
        status=status.HTTP_202_ACCEPTED,
    )


class BankListView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={
            200: inline_serializer(
                name="BankListResponse",
                fields={
                    "banks": drf_serializers.ListField(
                        child=inline_serializer(
                            name="BankItem",
                            fields={
                                "name": drf_serializers.CharField(),
                                "code": drf_serializers.CharField(),
                            },
                        )
                    )
                },
            )
        }
    )
    def get(self, request):
        try:
            banks = paystack.list_banks()
        except paystack.PaystackError as exc:
            return Response(
                {"error": exc.message},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        data = [
            {"name": bank.get("name", ""), "code": str(bank.get("code", ""))}
            for bank in banks
            if bank.get("code")
        ]
        return Response({"banks": data}, status=status.HTTP_200_OK)


class PayoutAccountView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: PayoutAccountSerializer})
    def get(self, request):
        wallet = _get_vendor_wallet(request.user)
        if not wallet:
            return Response(
                {"error": "Wallet not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        account = PayoutAccount.objects.filter(vendor=wallet).first()
        if not account:
            return Response(
                {"error": "No payout account saved."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(PayoutAccountSerializer(account).data)

    @extend_schema(
        request=BankAccountSerializer,
        responses={200: PayoutAccountSerializer, 201: PayoutAccountSerializer},
    )
    def post(self, request):
        user = request.user
        if getattr(user, "role", None) != "vendor":
            return Response(
                {"error": "Only vendors can add a payout account."},
                status=status.HTTP_403_FORBIDDEN,
            )
        wallet = _get_vendor_wallet(user)
        if not wallet:
            return Response(
                {"error": "Wallet not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = BankAccountSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        bank_code = str(serializer.validated_data["bank_code"]).strip()
        account_number = str(serializer.validated_data["account_number"]).strip()
        bank_name = (serializer.validated_data.get("bank_name") or "").strip()

        try:
            resolved = paystack.resolve_account(account_number, bank_code)
        except paystack.PaystackError as exc:
            return Response(
                {"error": exc.message},
                status=status.HTTP_400_BAD_REQUEST,
            )
        account_name = resolved.get("account_name")
        if not account_name:
            return Response(
                {"error": "Could not resolve the bank account name."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        existing = PayoutAccount.objects.filter(vendor=wallet).first()
        if (
            existing
            and existing.bank_code == bank_code
            and existing.account_number == account_number
            and existing.recipient_code
        ):
            existing.account_name = account_name
            if bank_name:
                existing.bank_name = bank_name
            existing.save()
            return Response(
                PayoutAccountSerializer(existing).data,
                status=status.HTTP_200_OK,
            )

        if not bank_name:
            try:
                banks = paystack.list_banks()
                for bank in banks:
                    if str(bank.get("code", "")) == bank_code:
                        bank_name = bank.get("name", "")
                        break
            except paystack.PaystackError:
                bank_name = ""

        try:
            recipient = paystack.create_transfer_recipient(
                account_name, account_number, bank_code
            )
        except paystack.PaystackError as exc:
            return Response(
                {"error": exc.message},
                status=status.HTTP_400_BAD_REQUEST,
            )
        recipient_code = recipient.get("recipient_code")
        if not recipient_code:
            return Response(
                {"error": "Could not create a Paystack transfer recipient."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if existing:
            existing.bank_code = bank_code
            existing.bank_name = bank_name
            existing.account_number = account_number
            existing.account_name = account_name
            existing.recipient_code = recipient_code
            existing.save()
            account = existing
            response_status = status.HTTP_200_OK
        else:
            account = PayoutAccount.objects.create(
                vendor=wallet,
                bank_code=bank_code,
                bank_name=bank_name,
                account_number=account_number,
                account_name=account_name,
                recipient_code=recipient_code,
            )
            response_status = status.HTTP_201_CREATED

        return Response(
            PayoutAccountSerializer(account).data,
            status=response_status,
        )


class WithdrawView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="Idempotency-Key",
                type=str,
                location=OpenApiParameter.HEADER,
                required=False,
                description=(
                    "Optional unique key for this withdrawal attempt. Replaying "
                    "the same key returns the existing withdrawal without "
                    "debiting the wallet again."
                ),
            )
        ],
        request=WithdrawSerializer,
        responses={
            200: inline_serializer(
                name="WithdrawResult",
                fields={
                    "message": drf_serializers.CharField(),
                    "reference": drf_serializers.CharField(),
                    "status": drf_serializers.CharField(),
                    "amount": drf_serializers.CharField(),
                    "requires_otp": drf_serializers.BooleanField(required=False),
                    "transfer_code": drf_serializers.CharField(required=False),
                    "completed_at": drf_serializers.DateTimeField(required=False),
                },
            )
        },
    )
    def post(self, request):
        user = request.user
        if getattr(user, "role", None) != "vendor":
            return Response(
                {"error": "Only vendors can withdraw."},
                status=status.HTTP_403_FORBIDDEN,
            )
        wallet = _get_vendor_wallet(user)
        if not wallet:
            return Response(
                {"error": "Wallet not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        payout = PayoutAccount.objects.filter(vendor=wallet).first()
        if not payout:
            return Response(
                {"error": "Add and verify a payout bank account first."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = WithdrawSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        amount = serializer.validated_data["amount"].quantize(Decimal("0.01"))
        raw_key = (
            request.headers.get("Idempotency-Key")
            or serializer.validated_data.get("idempotency_key")
            or ""
        )
        idempotency_key = str(raw_key).strip()
        if len(idempotency_key) > 100:
            return Response(
                {"error": "Idempotency-Key must be at most 100 characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        idempotency_key = idempotency_key or None
        if amount < MIN_WITHDRAWAL_AMOUNT:
            return Response(
                {
                    "error": (
                        f"Minimum withdrawal amount is NGN "
                        f"{MIN_WITHDRAWAL_AMOUNT:.2f}."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        reference = f"WDR-{uuid.uuid4().hex[:20]}".upper()
        try:
            with transaction.atomic():
                locked_wallet = VendorWallet.objects.select_for_update().get(
                    pk=wallet.pk
                )
                if idempotency_key:
                    existing = WithdrawalRequest.objects.filter(
                        vendor=locked_wallet,
                        idempotency_key=idempotency_key,
                    ).first()
                    if existing:
                        return _existing_withdrawal_response(existing)
                else:
                    cutoff = timezone.now() - timedelta(
                        seconds=DUPLICATE_WITHDRAWAL_WINDOW_SECONDS
                    )
                    recent = (
                        WithdrawalRequest.objects.filter(
                            vendor=locked_wallet,
                            amount=amount,
                            recipient_code=payout.recipient_code,
                            status__in=["PENDING", "PROCESSING", "COMPLETED"],
                            created_at__gte=cutoff,
                        )
                        .order_by("-created_at")
                        .first()
                    )
                    if recent:
                        return Response(
                            {
                                "error": (
                                    "A matching withdrawal was submitted moments ago. "
                                    "To intentionally submit another identical "
                                    "withdrawal, retry with a new Idempotency-Key "
                                    "header."
                                ),
                                "reference": recent.reference,
                                "status": recent.status,
                                "amount": str(recent.amount),
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                if locked_wallet.balance < amount:
                    return Response(
                        {"error": "Insufficient wallet balance."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                locked_wallet.balance = locked_wallet.balance - amount
                locked_wallet.save(update_fields=["balance"])
                withdrawal = WithdrawalRequest.objects.create(
                    vendor=locked_wallet,
                    amount=amount,
                    reference=reference,
                    status="PROCESSING",
                    bank_code=payout.bank_code,
                    bank_name=payout.bank_name,
                    account_number=payout.account_number,
                    account_name=payout.account_name,
                    recipient_code=payout.recipient_code,
                    idempotency_key=idempotency_key,
                )
        except IntegrityError:
            existing = WithdrawalRequest.objects.filter(
                vendor=wallet, idempotency_key=idempotency_key
            ).first()
            if existing:
                return _existing_withdrawal_response(existing)
            return Response(
                {"error": "Duplicate withdrawal request. Please try again."},
                status=status.HTTP_409_CONFLICT,
            )

        try:
            data = paystack.initiate_transfer(
                amount_kobo=int(amount * 100),
                recipient_code=payout.recipient_code,
                reference=reference,
            )
        except paystack.PaystackError as exc:
            w = _fail_and_refund(withdrawal, exc.message)
            return Response(
                {
                    "error": exc.message,
                    "reference": w.reference,
                    "status": w.status,
                    "amount": str(w.amount),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return _apply_transfer_result(withdrawal, data)


class FinalizeWithdrawView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=WithdrawFinalizeSerializer,
        responses={200: WithdrawalRequestSerializer},
    )
    def post(self, request):
        wallet = _get_vendor_wallet(request.user)
        if not wallet:
            return Response(
                {"error": "Wallet not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = WithdrawFinalizeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reference = serializer.validated_data["reference"]
        otp = serializer.validated_data["otp"]
        withdrawal = WithdrawalRequest.objects.filter(
            reference=reference, vendor=wallet
        ).first()
        if not withdrawal:
            return Response(
                {"error": "Withdrawal request not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if withdrawal.status in ("COMPLETED", "FAILED"):
            return Response(WithdrawalRequestSerializer(withdrawal).data)
        if not withdrawal.transfer_code:
            return Response(
                {"error": "No pending transfer to finalize."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            data = paystack.finalize_transfer(withdrawal.transfer_code, otp)
        except paystack.PaystackError as exc:
            return Response(
                {"error": exc.message},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if (data.get("status") or "").lower() != "success":
            try:
                verify_data = paystack.verify_transfer(withdrawal.reference)
                if verify_data.get("status"):
                    data = verify_data
            except paystack.PaystackError:
                pass

        return _apply_transfer_result(withdrawal, data)


class VerifyWithdrawView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: WithdrawalRequestSerializer})
    def get(self, request, reference):
        wallet = _get_vendor_wallet(request.user)
        if not wallet:
            return Response(
                {"error": "Wallet not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        withdrawal = WithdrawalRequest.objects.filter(
            reference=reference, vendor=wallet
        ).first()
        if not withdrawal:
            return Response(
                {"error": "Withdrawal request not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if withdrawal.status in ("COMPLETED", "FAILED"):
            return Response(WithdrawalRequestSerializer(withdrawal).data)

        try:
            data = paystack.verify_transfer(reference)
        except paystack.PaystackError as exc:
            status_code = str(
                exc.payload.get("_status_code")
                or exc.payload.get("status_code")
                or ""
            )
            if status_code == "404" or "not found" in exc.message.lower():
                w = _fail_and_refund(withdrawal, exc.message)
                return Response(WithdrawalRequestSerializer(w).data)
            return Response(
                {"error": exc.message},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        transfer_status = (data.get("status") or "").lower()
        if transfer_status == "success":
            w = _mark_completed(withdrawal)
            return Response(WithdrawalRequestSerializer(w).data)
        if transfer_status in ("failed", "abandoned", "reversed"):
            reason = (
                data.get("reason")
                or data.get("gateway_response")
                or f"Transfer {transfer_status}."
            )
            w = _fail_and_refund(withdrawal, reason, allow_completed=True)
            return Response(WithdrawalRequestSerializer(w).data)
        if transfer_status == "otp":
            updates = {"otp_required": True}
            if data.get("transfer_code"):
                updates["transfer_code"] = data["transfer_code"]
            WithdrawalRequest.objects.filter(pk=withdrawal.pk).update(**updates)
            withdrawal.refresh_from_db()

        return Response(WithdrawalRequestSerializer(withdrawal).data)


class WithdrawalListView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: WithdrawalRequestSerializer(many=True)})
    def get(self, request):
        wallet = _get_vendor_wallet(request.user)
        if not wallet:
            return Response([])
        withdrawals = WithdrawalRequest.objects.filter(vendor=wallet).order_by(
            "-created_at"
        )
        return Response(WithdrawalRequestSerializer(withdrawals, many=True).data)


class PaystackWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(
        request=None,
        responses={
            200: inline_serializer(
                name="PaystackWebhookResponse",
                fields={"status": drf_serializers.CharField()},
            )
        },
    )
    def post(self, request):
        raw_body = request.body
        signature = (
            request.headers.get("x-paystack-signature")
            or request.META.get("HTTP_X_PAYSTACK_SIGNATURE")
            or ""
        )
        if not paystack.verify_webhook_signature(raw_body, signature):
            return Response(
                {"error": "Invalid signature."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        try:
            event = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return Response(
                {"error": "Invalid payload."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(event, dict):
            return Response(
                {"error": "Invalid payload."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        event_type = event.get("event")
        data = event.get("data") or {}
        reference = data.get("reference")
        if not reference:
            return Response({"status": "ignored"}, status=status.HTTP_200_OK)

        if event_type == "charge.success":
            topup = TopUpMOdel.objects.filter(reference=reference).first()
            if not topup:
                return Response({"status": "ignored"}, status=status.HTTP_200_OK)
            if data.get("status") and str(data["status"]).lower() != "success":
                return Response({"status": "ignored"}, status=status.HTTP_200_OK)
            if data.get("currency") and str(data["currency"]).upper() != "NGN":
                return Response(
                    {"status": "ignored", "reason": "unsupported currency"},
                    status=status.HTTP_200_OK,
                )
            if not _topup_amount_matches(topup, data):
                return Response(
                    {"status": "ignored", "reason": "amount mismatch"},
                    status=status.HTTP_200_OK,
                )
            _complete_topup(topup)
            return Response({"status": "ok"}, status=status.HTTP_200_OK)

        if event_type in ("charge.failed", "charge.abandoned"):
            topup = TopUpMOdel.objects.filter(reference=reference).first()
            if topup:
                _mark_topup_failed(topup)
            return Response({"status": "ok"}, status=status.HTTP_200_OK)

        withdrawal = WithdrawalRequest.objects.filter(reference=reference).first()
        if not withdrawal:
            return Response({"status": "ignored"}, status=status.HTTP_200_OK)

        if event_type == "transfer.success":
            _mark_completed(withdrawal)
        elif event_type in ("transfer.failed", "transfer.reversed"):
            reason = (
                data.get("reason")
                or data.get("gateway_response")
                or f"Transfer {event_type.split('.')[-1]}."
            )
            _fail_and_refund(
                withdrawal,
                reason,
                allow_completed=(event_type == "transfer.reversed"),
            )
        return Response({"status": "ok"}, status=status.HTTP_200_OK)
