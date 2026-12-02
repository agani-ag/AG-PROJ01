"""Model signals for SyncUp Live (user, 3 Dec 2026: chats must feel instant)."""
from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .models import AppAccount, AppChatMessage


@receiver(pre_save, sender=AppAccount, dispatch_uid="account_about_before")
def _account_about_before(sender, instance, **kwargs):
    """Remember the date of birth and gender before a save, to see if they change."""
    if instance.pk:
        instance._about_before = AppAccount.objects.filter(pk=instance.pk).values("date_of_birth", "gender").first()


@receiver(post_save, sender=AppAccount, dispatch_uid="account_about_after")
def _account_about_after(sender, instance, created, **kwargs):
    """Date of birth or gender changed — by the admin panel, or the person on one phone: the account's open apps fetch
    it at once (user, 3 Dec 2026: Talk switches on at 18+, Cycle follows the gender). SyncUp Live, best effort."""
    before = getattr(instance, "_about_before", None)
    if created or before is None:
        return
    if before["date_of_birth"] != instance.date_of_birth or before["gender"] != instance.gender:
        from . import live
        account_id = instance.pk
        transaction.on_commit(lambda: live.publish(f"acct:{account_id}", {"kind": "sync", "what": "account"}))


@receiver(post_save, sender=AppAccount, dispatch_uid="account_talk_id")
def _account_talk_id(sender, instance, created, **kwargs):
    """A new account gets its Talk ID at once (user, 3 Dec 2026) — disabled until its date of birth says 18+."""
    if created:
        from . import pesu
        transaction.on_commit(lambda: pesu.ensure_for_account(instance))


@receiver(post_save, sender=AppChatMessage, dispatch_uid="chat_message_live")
def _chat_message_live(sender, instance, created, **kwargs):
    """A new chat-with-admin message from anywhere (the app, the web chat, the console) goes out over SyncUp Live
    once it's saved: the person's open apps and the support agents show it at once."""
    if created:
        from . import live
        transaction.on_commit(lambda: live.chat_message(instance))
