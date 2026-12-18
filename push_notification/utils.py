"""Send web push messages to a user's subscribed browsers.

Pushes go out on a background thread so API requests and the chat socket
never wait on the browser push services. If VAPID keys are not configured,
nothing is sent.
"""
import json
import logging
import threading

from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

logger = logging.getLogger(__name__)


def push_enabled():
    return bool(getattr(settings, "VAPID_PRIVATE_KEY", "") and getattr(settings, "VAPID_PUBLIC_KEY", ""))


def send_push_to_user(user, title, body, link="", notification_type="general", notification_id=None):
    if not push_enabled():
        return
    from .models import PushSubscription

    subs = list(PushSubscription.objects.filter(user=user))
    if not subs:
        return
    payload = json.dumps(
        {
            "title": title,
            "body": body,
            "link": link or "/",
            "type": notification_type,
            "id": str(notification_id) if notification_id else None,
        }
    )
    _run_in_background(_deliver, subs, payload)


def _run_in_background(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def _deliver(subs, payload):
    from pywebpush import WebPushException, webpush

    from .models import PushSubscription

    try:
        for sub in subs:
            try:
                webpush(
                    subscription_info=sub.as_subscription_info(),
                    data=payload,
                    vapid_private_key=settings.VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": settings.VAPID_SUBJECT},
                    ttl=60 * 60 * 24,
                    timeout=10,
                )
                PushSubscription.objects.filter(pk=sub.pk).update(last_used_at=timezone.now())
            except WebPushException as exc:
                code = getattr(exc.response, "status_code", None)
                if code in (404, 410):
                    # The browser dropped this subscription; forget it.
                    PushSubscription.objects.filter(pk=sub.pk).delete()
                else:
                    logger.warning("Web push failed (%s): %s", code, exc)
            except Exception:  # never let a push failure crash anything
                logger.exception("Web push error")
    finally:
        close_old_connections()
