"""Model signals for SyncUp Live (user, 3 Dec 2026: chats must feel instant)."""
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AppAccount, AppChatMessage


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
