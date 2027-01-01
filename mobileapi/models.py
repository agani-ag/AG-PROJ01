"""
Data models for the standalone SyncUp mobile API (`com.agani.syncup`).

Fully isolated from the existing `syncup` app: no foreign keys to any existing
table, its own account/credential system (not Django `User`), its own token auth.
See md/syncup-android-backend-plan.md.
"""
import json
import hashlib
import secrets
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from . import link_icons

# How long an issued bearer token stays valid. After this the app gets a 401 and
# transparently returns the user to the login screen (see the app's 401 handling).
TOKEN_TTL_DAYS = 60


# =============== App account (mobile-only credentials) ===============
ACCOUNT_SOURCE_CHOICES = [
    ("admin", "Admin"),
    ("partner", "Partner"),
    ("self", "Self sign-up"),
]

# Tools → Cloudinary in the app (mobileapi/cloud_api.py).
CLOUDINARY_ACCESS_CHOICES = [
    ("off", "Off"),
    ("own", "Own folder"),
    ("all", "Everything"),
]


GENDER_CHOICES = [("female", "Female"), ("male", "Male"), ("other", "Other")]


def age_on(born, day):
    """Whole years from [born] to [day]."""
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


class AppAccount(models.Model):
    """A mobile app user. Separate from Django `User` (which is admin-only).

    Signs in with a password plus ONE of: email, phone (India, stored +91XXXXXXXXXX) or username.
    Each is unique when set. Every account keeps at least one of email / phone; a self sign-up or a
    partner-added user may have only a phone. The username is always the person's own, added later
    from the app.
    """

    name = models.CharField(max_length=100)
    email = models.EmailField(unique=True, null=True, blank=True)
    phone = models.CharField(max_length=16, unique=True, null=True, blank=True)
    username = models.CharField(max_length=30, unique=True, null=True, blank=True)
    # About the person (user, 2 Dec 2026): asked when they first open Pesu (18+ check) or Cycle (whose diary).
    # The app sets the date of birth once; an admin can correct it here. Signed out, the phone keeps its own.
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=6, blank=True, default="", choices=GENDER_CHOICES)
    # Agreed to the Talk rules on the sign-up page (user, 11 Dec 2026: the date of birth and the rules are on the sign-up
    # page, so Talk opens straight away). Empty: an account from before, or made by the admin / a partner — Talk asks once.
    talk_rules_at = models.DateTimeField(null=True, blank=True)
    # How the account came to exist (drives the Accounts filter and a few partner rules).
    source = models.CharField(max_length=10, choices=ACCOUNT_SOURCE_CHOICES, default="admin")
    password = models.CharField(max_length=128)  # PBKDF2 hash, never plaintext
    is_active = models.BooleanField(default=True)
    # Support agent: when on, this user's in-app Chat opens the full support inbox (all users'
    # conversations, excluding their own) and their replies appear to end users as "Admin".
    admin_chat_mode = models.BooleanField(
        default=False,
        help_text="Support agent — their app Chat opens the admin inbox instead of a personal chat.",
    )
    # No longer used: replaced by `general_links` below (2026-10-28). Kept because server
    # migrations only ever add.
    show_general_links = models.BooleanField(
        default=True,
        help_text="Unused — kept for a future migration. See general_links.",
    )
    # The admin's general links for this user. Blank = automatic: hidden for partner users (created
    # or added by a partner — they see only their partner links), shown for everyone else. On / Off
    # = the admin's own choice for this user, from the account page.
    general_links = models.BooleanField(
        null=True, blank=True, default=None,
        help_text="General links: blank = automatic (off for partner users); on / off = set by the admin.",
    )
    # No longer used: Radio is on/off for everyone from the Radio page (AppConfig.radio_enabled).
    # Kept unchanged so no migration is needed; safe to drop later.
    radio_enabled = models.BooleanField(
        default=True,
        help_text="Show the in-app Radio feature for this user (only when the master radio switch is on too).",
    )
    # Tools → Cloudinary in the app (2026-11-26). off: no tile. own: their own folder only
    # (<CLOUDINARY_FOLDER>/accounts/<id>; the server signs each upload, delete and rename). all: every folder
    # and file — their app is given the API key (admins / staff only).
    cloudinary_access = models.CharField(
        max_length=4, choices=CLOUDINARY_ACCESS_CHOICES, default="off",
        help_text="Cloudinary in the app: off, their own folder, or everything (admins / staff).",
    )
    # No longer used: Chat is on/off for every signed-in user from the master switch only
    # (AppConfig.chat_enabled) — the per-account toggle was dropped 2026-10-09. Kept unchanged so no
    # migration is needed; safe to drop later.
    chat_enabled = models.BooleanField(
        default=True,
        help_text="Unused — kept for a future migration. Chat shows for every signed-in user now.",
    )
    # Partner-first accounts sign in with the partner password until the user sets their own; while
    # this is on, a password reset by that partner also resets the SyncUp sign-in.
    partner_signin = models.BooleanField(default=False)
    # The partner that CREATED this account (partner-first). Blank = admin or self sign-up. Partner
    # access itself lives on PartnerConnection (one per partner); this only records the origin.
    partner = models.ForeignKey(
        "AppPartner", on_delete=models.SET_NULL, null=True, blank=True, related_name="accounts",
    )
    last_login = models.DateTimeField(null=True, blank=True)
    # Last time this user's app polled the chat screen — used to skip the admin-reply push
    # while they're actively looking at the chat.
    chat_last_seen_at = models.DateTimeField(null=True, blank=True)
    # Short-lived "user is typing" signal (set a few seconds ahead while they type).
    chat_typing_until = models.DateTimeField(null=True, blank=True)
    # Short-lived "admin is typing" signal (shown to the user in the app chat).
    chat_admin_typing_until = models.DateTimeField(null=True, blank=True)
    # Last time the admin had THIS user's chat open in the console (drives the "admin active" dot).
    admin_last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def set_password(self, raw_password):
        self.password = make_password(raw_password)

    def check_password(self, raw_password):
        return check_password(raw_password, self.password)

    @property
    def age(self):
        """Whole years today from the date of birth; None without one (admin Accounts shows it)."""
        return age_on(self.date_of_birth, timezone.localdate()) if self.date_of_birth else None

    def is_partner_user(self, partner_count=None):
        """Created by a partner, or added by one (any partner connection, whatever its status).
        `partner_count`: a Count("partner_connections") annotation, to skip the query in lists."""
        if self.source == "partner":
            return True
        if partner_count is not None:
            return partner_count > 0
        return bool(self.pk) and self.partner_connections.exists()

    def gets_general_links(self, partner_count=None):
        """The app shows this user the admin's general links: the admin's choice when set,
        otherwise everyone except partner users."""
        if self.general_links is not None:
            return self.general_links
        return not self.is_partner_user(partner_count)

    def is_active_on_chat(self, window_seconds=15):
        """True if the user's chat screen polled within the last `window_seconds` (i.e. they're
        currently looking at the chat), so an admin reply doesn't need a push notification."""
        if not self.chat_last_seen_at:
            return False
        return (timezone.now() - self.chat_last_seen_at).total_seconds() < window_seconds

    def is_typing(self):
        """True while the user is actively typing (their app pinged within the TTL)."""
        return bool(self.chat_typing_until and self.chat_typing_until > timezone.now())

    def is_admin_typing(self):
        """True while the admin is actively typing a reply (shown to the user in the app)."""
        return bool(self.chat_admin_typing_until and self.chat_admin_typing_until > timezone.now())

    def is_admin_online(self, window_seconds=30):
        """True if the admin currently has this user's chat open in the console."""
        if not self.admin_last_seen_at:
            return False
        return (timezone.now() - self.admin_last_seen_at).total_seconds() < window_seconds

    def save(self, *args, **kwargs):
        # Blank identifiers are stored as NULL so the unique constraints ignore them.
        self.email = (self.email or "").strip().lower() or None
        self.phone = (self.phone or "").strip() or None
        self.username = (self.username or "").strip().lower() or None
        if self.name:
            self.name = self.name.strip()
        super().save(*args, **kwargs)

    @property
    def login_label(self):
        """The best identifier to show for this account (email, then phone, then @username)."""
        return self.email or self.phone or (f"@{self.username}" if self.username else f"#{self.pk}")

    def __str__(self):
        return f"{self.name} <{self.login_label}>"


# =============== Bearer token ===============
class AppAuthToken(models.Model):
    """Opaque bearer token issued at login; sent as `Authorization: Bearer <key>`."""

    key = models.CharField(max_length=40, unique=True, db_index=True)
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="tokens")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    # The install this token signed in on (set at login or when the device registers), so the admin
    # can sign out one device. Blank for older tokens — "sign out all" still covers those.
    device_id = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    @classmethod
    def issue(cls, account, ttl_days=TOKEN_TTL_DAYS, device_id=""):
        return cls.objects.create(
            key=secrets.token_hex(20),
            account=account,
            expires_at=timezone.now() + timedelta(days=ttl_days),
            device_id=(device_id or "")[:255],
        )

    @property
    def is_valid(self):
        if self.revoked:
            return False
        if self.expires_at and self.expires_at < timezone.now():
            return False
        return True

    def __str__(self):
        return f"{self.account.login_label} · {self.key[:8]}…"


# =============== Partner (B2B provisioning API) ===============
class AppPartner(models.Model):
    """A partner that can create/manage its own users + links via /partner/v1/.

    Authenticates with an API key sent as `Authorization: Bearer <key>`. Only the SHA-256 hash of
    the key is stored, so the raw key is shown once at creation and can't be recovered — only
    regenerated. Every Partner-API request is scoped to `self.accounts` (see AppAccount.partner)."""

    name = models.CharField(max_length=100)
    api_key_hash = models.CharField(max_length=64, unique=True, db_index=True)  # sha256 hex
    # Raw HMAC secret the partner uses to verify our action-callback signatures (stored plaintext
    # because we must recompute the HMAC on every callback). Shown to the admin, not the public.
    signing_secret = models.CharField(max_length=64, default="")
    contact_email = models.EmailField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    rate_limit_per_min = models.PositiveIntegerField(
        default=120, help_text="Max Partner-API requests per minute for this partner.",
    )
    # Telegram relay: by default a partner may only send to the chats listed in its
    # PartnerTelegramChat allowlist, so one partner can't message another partner's group.
    telegram_allow_any = models.BooleanField(
        default=False,
        help_text="Let this partner send Telegram messages to ANY chat our bot can reach "
                  "(skips its allowed-chats list). Leave off unless you trust it completely.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    @staticmethod
    def hash_key(raw_key):
        return hashlib.sha256(raw_key.encode()).hexdigest()

    @classmethod
    def issue(cls, name, contact_email=""):
        """Create a partner; returns (partner, raw_key). The raw key is shown ONCE."""
        raw_key = cls._new_key()
        partner = cls.objects.create(
            name=name.strip(), contact_email=(contact_email or "").strip() or None,
            api_key_hash=cls.hash_key(raw_key),
            signing_secret=secrets.token_urlsafe(24),
        )
        return partner, raw_key

    def regenerate_key(self):
        """Roll the API key (old one stops working immediately). Returns the new raw key."""
        raw_key = self._new_key()
        self.api_key_hash = self.hash_key(raw_key)
        self.save(update_fields=["api_key_hash"])
        return raw_key

    @staticmethod
    def _new_key():
        return "sk_" + secrets.token_urlsafe(32)

    def __str__(self):
        return self.name


# =============== Telegram chats a partner may send to ===============
class PartnerTelegramChat(models.Model):
    """One Telegram chat id a partner is allowed to send to (its own group or a person's DM).

    The partner tells us the chat id after adding our bot to its group; the admin saves it here
    from the Telegram page. Sends to any other chat are refused, so partners stay isolated from
    each other's groups. A partner with `telegram_allow_any` on skips this list entirely.
    """

    partner = models.ForeignKey(
        AppPartner, on_delete=models.CASCADE, related_name="telegram_chats",
    )
    chat_id = models.CharField(max_length=64)
    label = models.CharField(
        max_length=120, blank=True, default="",
        help_text="What this chat is, e.g. “Acme ops group”. Shown in the logs instead of the raw id.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["partner__name", "label", "chat_id"]
        constraints = [
            models.UniqueConstraint(fields=["partner", "chat_id"], name="uniq_partner_telegram_chat"),
        ]
        indexes = [models.Index(fields=["partner", "chat_id"])]

    @classmethod
    def allows(cls, partner, chat_id):
        """True if this partner may send to chat_id."""
        if partner is None:
            return False
        if partner.telegram_allow_any:
            return True
        return cls.objects.filter(
            partner=partner, chat_id=str(chat_id).strip(), is_active=True,
        ).exists()

    @classmethod
    def touch(cls, partner, chat_id):
        """Record that a chat was just used (shown on the Telegram page)."""
        cls.objects.filter(partner=partner, chat_id=str(chat_id).strip()).update(
            last_used_at=timezone.now(),
        )

    def __str__(self):
        return f"{self.partner.name} → {self.label or self.chat_id}"


# =============== Every chat our Telegram bot is in (the registry) ===============
class TelegramChat(models.Model):
    """A group, channel or person our bot has been seen in — "who is using this bot".

    Telegram has no "list my chats" call. A bot only learns a chat exists when an update arrives
    (it was added to a group, someone messaged or mentioned it) or when we ask getChat about an id
    we already hold. So this table is built from three sources and kept here permanently:

      * scan  — getUpdates, run from the Telegram page and the push cron;
      * seed  — chat ids we already know from the send log and the partner allow-lists;
      * refresh — getChat / getChatMember on a known id, which also tells us whether the bot is
                  still a member or was removed.
    """

    STATUS = [
        ("member", "Member"),
        ("administrator", "Administrator"),
        ("creator", "Owner"),
        ("restricted", "Restricted"),
        ("left", "Left"),
        ("kicked", "Removed"),
        ("unknown", "Unknown"),
    ]
    IN_CHAT = ("member", "administrator", "creator", "restricted")

    chat_id = models.CharField(max_length=64, unique=True)
    title = models.CharField(max_length=200, blank=True, default="")
    chat_type = models.CharField(max_length=20, blank=True, default="")  # private/group/supergroup/channel
    username = models.CharField(max_length=64, blank=True, default="")   # public @name, if any
    member_count = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default="unknown")
    # Who added our bot (from the my_chat_member update), for groups we saw being set up.
    added_by = models.CharField(max_length=120, blank=True, default="")
    note = models.CharField(max_length=200, blank=True, default="")
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_activity_at = models.DateTimeField(null=True, blank=True)   # last update seen from this chat
    last_checked_at = models.DateTimeField(null=True, blank=True)    # last getChat refresh
    last_error = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        ordering = ["-last_activity_at", "title", "chat_id"]
        indexes = [models.Index(fields=["-last_activity_at"]), models.Index(fields=["status"])]

    @property
    def display_name(self):
        return self.title or (f"@{self.username}" if self.username else self.chat_id)

    @property
    def in_chat(self):
        """True while the bot can still post here."""
        return self.status in self.IN_CHAT

    @property
    def is_private(self):
        return self.chat_type == "private"

    def __str__(self):
        return f"{self.display_name} ({self.chat_id})"



# =============== Partner connection (a partner's access key on an account) ===============
PARTNER_CONNECTION_STATUS = [
    ("not_enabled", "Not enabled"),
    ("enabled", "Enabled"),
    ("disabled", "Disabled by user"),
]

# Wrong partner passwords allowed on the app's Partners page before a cool-down.
PARTNER_MAX_ATTEMPTS = 5
PARTNER_LOCK_MINUTES = 15


class PartnerConnection(models.Model):
    """One partner's link to one SyncUp account. The account belongs to the person; each partner
    that adds them gets a connection with its OWN partner password. The user enables a partner in
    the app by entering that password, and can disable it any time. Only an enabled connection
    (that the partner hasn't suspended) lets the partner's links, prompts and pushes through."""

    partner = models.ForeignKey(AppPartner, on_delete=models.CASCADE, related_name="connections")
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="partner_connections")
    # The partner's own id for this user (their system's key), unique within the partner.
    external_id = models.CharField(max_length=128, null=True, blank=True)
    password = models.CharField(max_length=128)  # hash of the partner password
    status = models.CharField(max_length=12, choices=PARTNER_CONNECTION_STATUS, default="not_enabled")
    # The partner can suspend its own access (Partner API is_active / DELETE) without touching the account.
    partner_active = models.BooleanField(default=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    enabled_at = models.DateTimeField(null=True, blank=True)
    disabled_at = models.DateTimeField(null=True, blank=True)
    # An email / phone the partner sent that the person's own account is missing. It fills that
    # blank when the person turns this partner on (the partner password shows it's really them),
    # then clears — so a number shared in a family never picks up someone else's email.
    pending_email = models.EmailField(null=True, blank=True)
    pending_phone = models.CharField(max_length=16, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["partner__name"]
        constraints = [
            models.UniqueConstraint(fields=["partner", "account"], name="uniq_partner_account"),
            models.UniqueConstraint(
                fields=["partner", "external_id"],
                condition=models.Q(external_id__isnull=False),
                name="uniq_connection_external_id",
            ),
        ]

    def set_password(self, raw_password):
        self.password = make_password(raw_password)

    def check_password(self, raw_password):
        return check_password(raw_password, self.password)

    @property
    def is_live(self):
        """True when this partner can currently reach the user (enabled, not suspended)."""
        return self.status == "enabled" and self.partner_active and self.partner.is_active

    @property
    def is_locked(self):
        return bool(self.locked_until and self.locked_until > timezone.now())

    @property
    def pending_fields(self):
        return [f for f in ("email", "phone") if getattr(self, f"pending_{f}")]

    def fill_pending(self):
        """Fill the account's blank email / phone with what this partner sent (see `pending_*`).
        A value someone else has taken meanwhile, or a blank the person has filled themselves, is
        skipped. Returns the fields filled. Saves the account; the caller saves the connection."""
        a = self.account
        filled = []
        for field in ("email", "phone"):
            value = getattr(self, f"pending_{field}")
            setattr(self, f"pending_{field}", None)
            if value and not getattr(a, field) and \
                    not AppAccount.objects.filter(**{field: value}).exclude(id=a.id).exists():
                setattr(a, field, value)
                filled.append(field)
        if filled:
            try:
                with transaction.atomic():
                    a.save(update_fields=[*filled, "updated_at"])
            except IntegrityError:  # taken in the same instant — leave the account as it was
                a.refresh_from_db()
                filled = []
        return filled

    def __str__(self):
        return f"{self.partner.name} ↔ {self.account.login_label} ({self.status})"


# =============== Action / verification request (partner ↔ user bridge) ===============
class AppActionRequest(models.Model):
    """A partner-triggered action the target user completes on their phone (OTP shown, code
    entered, or a number selected). We deliver it via push, capture the user's response, and POST
    the signed result to the partner's callback_url. We DON'T verify anything — the partner does."""

    ACTION_TYPES = [
        ("otp", "OTP deliver"), ("code", "Code entry"), ("number", "Select a number"),
        ("notice", "Info + acknowledge"), ("approve", "Approve / Reject"),
    ]
    STATUS = [("pending", "Pending"), ("completed", "Completed"), ("expired", "Expired")]

    # Null = admin-initiated test (from the Test Verify console) — no partner, no callback.
    partner = models.ForeignKey(
        AppPartner, on_delete=models.CASCADE, related_name="action_requests", null=True, blank=True,
    )
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="action_requests")
    action_type = models.CharField(max_length=10, choices=ACTION_TYPES)
    title = models.CharField(max_length=120)
    message = models.CharField(max_length=300, blank=True)
    # Type-specific data: otp → {"code": "123456"}; code → {"length": 6}; number → {"numbers": [..]};
    # notice → {"body": "...", "cta_url": "https://…", "cta_label": "View details"} (long text lives
    # here, not in `message`, so it isn't capped at 300 chars); approve → optional
    # {"approve_label": "Approve", "reject_label": "Reject"}.
    params = models.JSONField(default=dict, blank=True)
    # Where we POST the signed result. Blank for admin tests (result is just recorded here).
    callback_url = models.URLField(max_length=500, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="pending")
    response = models.JSONField(null=True, blank=True)   # what the user entered/selected
    delivered = models.PositiveIntegerField(default=0)   # device push count
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["account", "status"])]

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    def __str__(self):
        return f"{self.action_type} → {self.account.login_label} ({self.status})"


# Icon names understood by the app (empty = Auto: the website's own icon) and their colours —
# one list for the admin picker and the APIs, see link_icons.py.
APP_ICON_CHOICES = link_icons.choices()
APP_ICON_COLOR_CHOICES = link_icons.color_choices()


# =============== Per-account links (the URL list shown in the app) ===============
def validate_ua_append(value):
    """A User-Agent append value must be one line of plain printable ASCII (a line break or control
    character would corrupt the HTTP header). Blank is allowed (= off)."""
    if value and any(ord(c) < 0x20 or ord(c) > 0x7E for c in value):
        raise ValidationError("Use plain printable characters only — no line breaks or control characters.")


class AppLink(models.Model):
    # Null = a GENERAL link, shown to every account. A set account = a personal link for just that user.
    account = models.ForeignKey(
        AppAccount, on_delete=models.CASCADE, related_name="links", null=True, blank=True,
    )
    title = models.CharField(max_length=100)
    url = models.URLField(max_length=500)
    description = models.CharField(max_length=200, null=True, blank=True)
    icon = models.CharField(max_length=50, null=True, blank=True, choices=APP_ICON_CHOICES)
    # The picked icon's colour (blank = blue). Ignored for Auto (the website's own icon).
    color = models.CharField(max_length=12, blank=True, default="", choices=APP_ICON_COLOR_CHOICES)
    is_active = models.BooleanField(default=True)
    # A partner's own key for this link (their system's id). Unique per account, so a partner can
    # replace-by-key: upserting a user's link with the same key updates it instead of duplicating.
    external_id = models.CharField(max_length=128, null=True, blank=True)
    # The partner that owns this link (blank = SyncUp admin link). A partner link is shown only
    # while that partner's connection on the account is enabled, grouped under the partner's name.
    partner = models.ForeignKey(
        AppPartner, on_delete=models.CASCADE, null=True, blank=True, related_name="links",
    )
    # On: the app puts the user's SyncUp page token (window.SyncUp.token) on this link's website,
    # so that site can push to them (see site_tokens.py). Off by default.
    give_token = models.BooleanField(
        default=False, help_text="Give this link's website the user's SyncUp token (window.SyncUp.token).",
    )
    # On a link with a value here, the app appends it to its User-Agent for a tab that STARTS at this
    # link's website, keeping it for the whole tab (across redirects to other sites) until it's
    # closed. NOT a secret — the User-Agent is sent to every site and resource the tab touches; it's a
    # "came from our app" marker, never auth (that stays on give_token). Blank = off. See
    # site_tokens.ua_rules_for and the app's UaTokens.
    ua_append = models.CharField(
        max_length=100, blank=True, default="", validators=[validate_ua_append],
        help_text="Append to the app's User-Agent for a tab that opens this link (not a secret). Blank = off.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]  # links always shown ascending by title
        indexes = [
            models.Index(fields=["account", "is_active"]),  # speeds the per-account active-link query
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["account", "external_id"],
                condition=models.Q(external_id__isnull=False),
                name="uniq_account_link_external_id",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.title:
            self.title = self.title.strip()
        if self.url:
            self.url = self.url.strip()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} ({self.account.login_label if self.account_id else 'general'})"


def usage_text(seconds):
    """Usage time with the seconds (user, 17 Nov 2026): "3 h 05 m 09 s", "12 m 30 s", "45 s", or "—"."""
    total = int(seconds or 0)
    if total <= 0:
        return "—"
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h} h {m:02d} m {s:02d} s"
    return f"{m} m {s:02d} s" if m else f"{s} s"


# =============== FCM device registration ===============
class AppDevice(models.Model):
    """One app install. `account` is whoever is signed in on it right now (blank = signed out);
    signing out detaches the account but the install keeps receiving public broadcasts."""

    account = models.ForeignKey(
        AppAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name="devices",
    )
    device_id = models.CharField(max_length=255, unique=True)
    fcm_token = models.TextField()
    platform = models.CharField(max_length=50, default="android")
    app_version = models.CharField(max_length=50, null=True, blank=True)
    last_seen = models.DateTimeField(default=timezone.now)
    # When this device last pulled the reminder list (its background/foreground reminder sync).
    last_reminder_sync_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    # ---- Install registry (every install says hello, signed in or not) ----
    # Issued on the first hello; later hellos for this device_id must present it, so nobody can
    # take over another install's row by guessing its id. Blank for rows from older app versions.
    device_secret = models.CharField(max_length=64, blank=True, default="")
    installed_at = models.DateTimeField(default=timezone.now)
    converted_at = models.DateTimeField(null=True, blank=True, help_text="First time an account signed in here.")
    os_version = models.CharField(max_length=40, blank=True, default="")
    locale = models.CharField(max_length=20, blank=True, default="")
    time_zone = models.CharField(max_length=60, blank=True, default="")
    country = models.CharField(max_length=4, blank=True, default="")  # from the connection; IP never stored
    device_model = models.CharField(max_length=80, blank=True, default="")
    webview_version = models.CharField(max_length=40, blank=True, default="")
    install_source = models.CharField(max_length=60, blank=True, default="")
    notifications_allowed = models.BooleanField(null=True, blank=True)
    updates_enabled = models.BooleanField(default=True, help_text="The app's 'SyncUp updates' switch.")
    # A TV (SyncUp's TV mode), from its check-in: the account's phones then get Tools → Remote.
    is_tv = models.BooleanField(default=False)
    # Usage time (16 Nov 2026): how long SyncUp has been open on this phone, in seconds, signed in or not.
    # The app measures it (opened → closed) and sends the total with its check-in; a phone with "Share
    # usage time" off doesn't send it.
    usage_seconds = models.PositiveIntegerField(default=0, help_text="Time SyncUp has been open on this phone (seconds).")
    # While the app is open it beats every 30 s (device/beat) with that total; closing it sends a last beat
    # that clears this. Set and recent = the app is open on this phone right now.
    active_at = models.DateTimeField(null=True, blank=True, help_text="Last 'SyncUp is open' heartbeat; blank once closed.")

    class Meta:
        ordering = ["-last_seen"]

    ACTIVE_WINDOW = timedelta(seconds=75)  # a beat every 30 s; two missed = not open any more

    @classmethod
    def active_now_q(cls):
        """Phones with SyncUp open right now (a heartbeat in the last ACTIVE_WINDOW)."""
        return models.Q(active_at__gte=timezone.now() - cls.ACTIVE_WINDOW)

    @property
    def is_active_now(self):
        return bool(self.active_at and self.active_at >= timezone.now() - self.ACTIVE_WINDOW)

    @classmethod
    def presence(cls, account_ids):
        """{account id: {"online", "last_seen_ms"}} from their phones, as the Devices page shows them: online
        while SyncUp is open on one of them, else when one last checked in (0 = no phone signed in)."""
        since = timezone.now() - cls.ACTIVE_WINDOW
        found = {i: {"online": False, "last_seen_ms": 0} for i in account_ids}
        rows = (cls.objects.filter(account_id__in=found).values("account_id").order_by()
                .annotate(seen=models.Max("last_seen"), beat=models.Max("active_at")))
        for r in rows:
            found[r["account_id"]] = {
                "online": bool(r["beat"] and r["beat"] >= since),
                "last_seen_ms": int(r["seen"].timestamp() * 1000) if r["seen"] else 0,
            }
        return found

    @property
    def usage_text(self):
        return usage_text(self.usage_seconds)

    @property
    def app_version_code(self):
        """The numeric app version (e.g. '6' → 6); 0 when unknown."""
        try:
            return int(str(self.app_version or "").split(".")[0])
        except ValueError:
            return 0

    def __str__(self):
        who = self.account.login_label if self.account_id else "signed out"
        return f"{who} · {self.device_id}"


# =============== Server-driven config (singleton) ===============
class AppConfig(models.Model):
    """Single-row config served by GET /app/v1/config (admin-managed)."""

    min_supported_version = models.IntegerField(default=1)
    # Android application id — used to build the Play Store / open-app links (e.g. the update screen).
    android_package_name = models.CharField(
        max_length=150, blank=True, default="com.agani.syncup",
        help_text="The Android app's package name (application id), e.g. com.agani.syncup.",
    )
    support_email = models.EmailField(null=True, blank=True)
    support_phone = models.CharField(max_length=30, null=True, blank=True)
    # Privacy policy page details (shown on the public /privacy/ page)
    privacy_company_name = models.CharField(max_length=120, default="SyncUp")
    privacy_effective_date = models.CharField(max_length=40, default="10 August 2026")
    privacy_contact_email = models.EmailField(
        null=True, blank=True, help_text="Privacy contact. Falls back to the support email if blank.",
    )
    announcement_active = models.BooleanField(default=False)
    announcement_title = models.CharField(max_length=120, null=True, blank=True)
    announcement_message = models.TextField(null=True, blank=True)
    announcement_fullscreen = models.BooleanField(
        default=False,
        help_text="Show the announcement as a full screen (like the update screen) instead of a banner.",
    )
    announcement_blocking = models.BooleanField(
        default=False,
        help_text="Full-screen only: no dismiss button; shows every launch until turned off "
                  "(use for maintenance/outage notices).",
    )
    feature_flags = models.JSONField(default=dict, blank=True)
    # Global on/off for the in-app chat. When off, the chat button is hidden for everyone
    # (regular users and support-agent/admin-chat-mode accounts alike).
    chat_enabled = models.BooleanField(
        default=True,
        help_text="Show the in-app chat button for everyone. Turn off to hide chat across the app.",
    )
    # Voice and video calls in that chat (support_calls.py; user, 1 Jan 2027).
    SUPPORT_CALLS = [("both", "Both can call"), ("support", "Only support can call"), ("off", "Off")]
    support_calls = models.CharField(
        max_length=8, choices=SUPPORT_CALLS, default="both",
        help_text="Voice and video calls between people and support, in the chat with admin.",
    )
    signup_enabled = models.BooleanField(
        default=False,
        help_text="Show 'Create account' in the app. Off = only admins and partners create accounts.",
    )
    # Master defaults for the Android/FCM block applied to every push (the send form can override
    # per-send). Stored as the friendly option keys the Push form reads/writes — see
    # fcm.build_android_config. Empty dict = plain notification (current behaviour).
    fcm_push_defaults = models.JSONField(default=dict, blank=True)
    # How often the external cron service calls /cron/push/dispatch. The dispatcher works at any
    # cadence; this only sets the shortest a server (cron) push may repeat and the banner text.
    # Change it here (no redeploy) to match whatever the cron is actually set to.
    cron_dispatch_interval_minutes = models.PositiveIntegerField(
        default=15, validators=[MinValueValidator(1)],
        help_text="Minutes — match this to your external cron's schedule (any value). Sets the "
                  "shortest a server push can repeat.",
    )

    # ---- Data-retention windows (days) for the cleanup job. 0 = never prune that table. ----
    # Expired auth tokens and expired sessions are always removed regardless of these.
    cleanup_log_days = models.PositiveIntegerField(
        default=30, help_text="Delete push/notification logs older than this many days (0 = keep all).",
    )
    # Page tokens from before per-site tokens (one signed token per account, or per link for app v6)
    # still push until this day. Set automatically to 60 days after the first request on the new
    # code, i.e. the release; see site_tokens.legacy_tokens_allowed().
    legacy_page_tokens_until = models.DateField(
        null=True, blank=True,
        help_text="Old-style page tokens (before per-site tokens) still work until this day.",
    )
    cleanup_chat_days = models.PositiveIntegerField(
        default=30, help_text="Delete chat messages older than this (unread messages are always kept; 0 = keep all).",
    )
    # Unread ones have their own days (user, 1 Jan 2027); 0 = kept until they're read, as before.
    cleanup_unread_chat_days = models.PositiveIntegerField(
        default=0, help_text="Delete chat messages nobody has read yet when older than this (0 = keep until read).",
    )
    cleanup_inactive_device_days = models.PositiveIntegerField(
        default=30, help_text="Delete deactivated devices not seen in this many days (0 = keep all).",
    )
    cleanup_done_reminder_days = models.PositiveIntegerField(
        default=14, help_text="Delete finished server (cron) reminders — sent/expired/failed — older than this (0 = keep all).",
    )

    # ---- Telegram relay (our bot; partners send reports/messages to their own groups/chats) ----
    # Stored in the DB (not env) so the bot can be swapped from the admin Telegram page. Blank =
    # Telegram relay disabled. The username is auto-filled from getMe when the token is verified.
    telegram_bot_token = models.CharField(max_length=100, blank=True, default="")
    telegram_bot_username = models.CharField(max_length=64, blank=True, default="")
    # Our own chat/group: where server-side reports (manage.py telegram_push) are delivered.
    # Add the bot above to that group, then paste its chat id here (Telegram page → Discover chats).
    telegram_admin_chat_id = models.CharField(
        max_length=64, blank=True, default="",
        help_text="Chat id for our own reports and alerts, e.g. -1001234567890.",
    )
    # Where the daily database backup goes (Telegram page → Daily database backup). Blank = off.
    telegram_backup_chat_id = models.CharField(max_length=64, blank=True, default="")
    # getUpdates is a queue: each call confirms everything before this id, so the next scan only
    # returns what's new. Telegram drops unconfirmed updates after ~24h, hence the cron scan.
    telegram_updates_offset = models.BigIntegerField(default=0)

    # ---- Pesu (anonymous chat in the app's Nearby section, 2 Dec 2026) — see mobileapi/pesu.py ----
    pesu_enabled = models.BooleanField(
        default=True, help_text="Master on/off for Pesu. Off: the app hides it and its API refuses.",
    )
    talk_calls_enabled = models.BooleanField(
        default=True, help_text="Voice and video calls in Talk. Off: the call buttons go and nobody can ring.",
    )

    # ---- Live radio (AudioSync broadcasters register their public stream URL here; the ingest
    # endpoint is open — see mobileapi/radio.py) ----
    radio_enabled = models.BooleanField(
        default=False, help_text="Master on/off for the in-app Radio feature.",
    )
    radio_heartbeat_interval_seconds = models.PositiveIntegerField(
        default=15, help_text="How often (seconds) a broadcaster heartbeats — sent back to AudioSync.",
    )
    radio_stale_after_seconds = models.PositiveIntegerField(
        default=45, help_text="Drop a channel this many seconds after its last heartbeat (≈3 missed beats).",
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "App configuration"
        verbose_name_plural = "App configuration"

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return "App configuration"


# =============== Push notification log / composer ===============
PUSH_SOURCE_CHOICES = [
    ("admin", "Push page"),
    ("test", "Test push"),
    ("scheduled", "Scheduled"),
    ("partner_api", "Partner API"),
    ("partner_token", "Partner website"),
    ("verification", "Verification"),
    ("chat", "Chat"),
    ("other", "Not recorded"),
]

PUSH_STATUS_CHOICES = [
    ("sent", "Sent"),
    ("partial", "Partly failed"),
    ("failed", "Failed"),
    ("no_devices", "No devices"),
    ("not_configured", "FCM not configured"),
    ("error", "Error"),
]


class AppNotificationLog(models.Model):
    """One push, whichever part of SyncUp sent it. Written by fcm.push(); browsed under
    Mobile App → Push Log. Creating a row in the Django admin sends it (see admin.py).

    `account` blank = not aimed at one user: a broadcast, or a chat alert to the support agents.
    Rows from before sources were tracked have source "other" and a blank status.
    """

    account = models.ForeignKey(
        AppAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name="notifications",
        help_text="Leave blank to broadcast to all active devices.",
    )
    partner = models.ForeignKey(
        AppPartner, on_delete=models.SET_NULL, null=True, blank=True, related_name="push_logs",
    )
    link = models.ForeignKey(
        AppLink, on_delete=models.SET_NULL, null=True, blank=True, related_name="push_logs",
    )
    # A website push to a signed-out phone (by that phone's page token): this one install only.
    device = models.ForeignKey(
        "AppDevice", on_delete=models.SET_NULL, null=True, blank=True, related_name="push_logs",
    )
    # The website that sent it with a page token ("portal.example.com"), for the log and the app.
    site = models.CharField(max_length=255, blank=True, default="")
    source = models.CharField(max_length=20, choices=PUSH_SOURCE_CHOICES, default="other", db_index=True)
    # Set for Push-page broadcasts to an audience (everyone / signed_out / signed_in) sent via topics.
    audience = models.CharField(max_length=12, blank=True, default="")
    status = models.CharField(max_length=20, choices=PUSH_STATUS_CHOICES, blank=True, default="",
                              db_index=True)
    title = models.CharField(max_length=200)
    body = models.TextField()
    data = models.JSONField(null=True, blank=True)
    image_url = models.CharField(max_length=500, null=True, blank=True)
    sent_at = models.DateTimeField(auto_now_add=True, db_index=True)
    devices = models.PositiveIntegerField(default=0, help_text="Device tokens the push was addressed to.")
    success_count = models.IntegerField(default=0)
    fail_count = models.IntegerField(default=0)
    error = models.TextField(null=True, blank=True)

    class Meta:
        ordering = ["-sent_at"]

    @property
    def target_label(self):
        """Who the push was for, in words."""
        if self.audience:
            label = {"everyone": "Everyone", "signed_out": "Signed out", "signed_in": "Signed in"}.get(
                self.audience, self.audience)
            return f"{label} (topic)"
        if self.account_id:
            return self.account.login_label
        if self.device_id:
            return "One phone (signed out)"
        if self.source == "chat":
            return "Support agents"
        if self.partner_id:
            return f"All {self.partner.name} users"
        if self.source == "test":
            return "Selected accounts"
        return "All devices"

    @property
    def data_json(self):
        return json.dumps(self.data, indent=2, ensure_ascii=False) if self.data else ""

    def __str__(self):
        return f"{self.title} → {self.target_label}"


# =============== Telegram relay log ===============
class AppTelegramLog(models.Model):
    """One Telegram message our bot sent on a partner's behalf (or from the admin test console).
    Addressed by raw chat_id — the partner adds our bot to their group/chat and sends us the id."""

    STATUS = [("sent", "Sent"), ("failed", "Failed")]

    # Null = sent from the admin Telegram page (no partner).
    partner = models.ForeignKey(
        AppPartner, on_delete=models.SET_NULL, null=True, blank=True, related_name="telegram_logs",
    )
    chat_id = models.CharField(max_length=64)
    text = models.TextField()
    status = models.CharField(max_length=10, choices=STATUS, default="sent")
    message_id = models.CharField(max_length=40, blank=True, default="")  # Telegram's message id
    error = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["-created_at"])]

    def __str__(self):
        return f"telegram → {self.chat_id} ({self.status})"


# =============== Live radio channels (AudioSync presence registry) ===============
class RadioChannel(models.Model):
    """One live radio station: an AudioSync broadcaster's public stream URL.

    Liveness is heartbeat-driven and evaluated at READ time (no cron): a channel counts as live
    only while `is_live` AND its last heartbeat is within AppConfig.radio_stale_after_seconds.
    Keyed by a stable `broadcaster_id` so reconnects/URL-rotations update one row (no duplicates);
    `session_id` guards against stale heartbeats/goodbyes from a previous run of the same broadcaster.
    """

    broadcaster_id = models.CharField(max_length=64, unique=True, db_index=True)
    name = models.CharField(max_length=120, default="Radio")
    stream_url = models.URLField(max_length=500)
    # Optional live channel the station serves next to its audio (ws:// or wss://). We only pass it
    # through to the app — nothing on the server connects to it.
    ws_url = models.CharField(max_length=500, blank=True, default="")
    session_id = models.CharField(max_length=64, blank=True, default="")
    is_live = models.BooleanField(default=True)
    now_playing = models.CharField(max_length=300, blank=True, default="")
    listeners = models.PositiveIntegerField(default=0)
    last_heartbeat_at = models.DateTimeField(default=timezone.now)
    # What the station's address offers: the radio, shared files or both. Same pass-through as ws_url.
    radio_on_air = models.BooleanField(default=True)
    files_enabled = models.BooleanField(default=False)
    files_protected = models.BooleanField(default=False)
    files_url = models.CharField(max_length=500, blank=True, default="")
    info_url = models.CharField(max_length=500, blank=True, default="")
    # The station on its own Wi-Fi (http://192.168.x.x:port/), for phones on that Wi-Fi.
    lan_url = models.CharField(max_length=60, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def is_fresh(self, stale_after_seconds):
        """Live AND heartbeated recently enough to still be on air."""
        if not self.is_live:
            return False
        return (timezone.now() - self.last_heartbeat_at).total_seconds() <= stale_after_seconds

    def __str__(self):
        return f"{self.name} ({'live' if self.is_live else 'off'})"



# =============== Scheduled reminders (server-authored, device-fired) ===============
REMINDER_RECURRENCE_CHOICES = [
    ("once", "Once"),
    ("daily", "Everyday"),
    ("interval", "Repeat N times"),
]

# How the notification actually reaches the user.
#   device — synced to the phone (GET /app/v1/reminders) and fired by a local alarm. Exact,
#            works offline, but Doze/OEM battery killers can drop it.
#   cron   — never synced to the phone; the server sends an FCM push when an external cron
#            service calls POST /cron/push/dispatch. Reliable, but only as punctual as the
#            cron interval.
REMINDER_DELIVERY_CHOICES = [
    ("device", "Reminder — fired by the phone (local alarm)"),
    ("cron", "Push — sent by the server (cron)"),
]

# Send state. Only meaningful for delivery="cron"; device rows stay at the default.
REMINDER_STATUS_CHOICES = [
    ("pending", "Pending"),
    ("sending", "Sending"),
    ("sent", "Sent"),
    ("failed", "Failed"),
    ("expired", "Expired"),
]


class AppReminder(models.Model):
    """A notification authored in the admin, delivered one of two ways (see `delivery`).

    `account` blank = broadcast to all accounts.

    delivery="device" (default): the app syncs these (`GET /app/v1/reminders`) and schedules a
    local notification for each; tapping it opens `link` in the in-app WebView. FCM is only used
    to nudge a re-sync. See md/syncup-android-backend-plan.md §12.

    delivery="cron": excluded from the sync entirely (so the phone never double-fires it) and
    sent from the server as an FCM push by the cron dispatcher — see cron_views.dispatch_push.
    """

    account = models.ForeignKey(
        AppAccount, on_delete=models.CASCADE, null=True, blank=True, related_name="reminders",
        help_text="Leave blank to send this reminder to all accounts.",
    )
    delivery = models.CharField(
        max_length=10, choices=REMINDER_DELIVERY_CHOICES, default="device",
        help_text="Who fires it: the phone's own alarm, or the server on the next cron run.",
    )
    title = models.CharField(max_length=200)
    body = models.TextField()
    link = models.ForeignKey(
        AppLink, on_delete=models.SET_NULL, null=True, blank=True, related_name="reminders",
        help_text="Optional — tapping the reminder opens this account link in the app.",
    )
    custom_url = models.URLField(
        max_length=500, null=True, blank=True,
        help_text="Optional HTTPS URL (campaign/form) to open on tap. Overrides the link above; "
                  "works for broadcasts too.",
    )
    image_url = models.URLField(
        max_length=500, null=True, blank=True,
        help_text="Optional HTTPS image shown in the expanded notification.",
    )
    scheduled_at = models.DateTimeField(help_text="When the reminder first fires (server/IST time).")
    recurrence = models.CharField(max_length=20, choices=REMINDER_RECURRENCE_CHOICES, default="once")
    repeat_interval_seconds = models.PositiveIntegerField(
        default=0,
        help_text="For 'Repeat N times': seconds between fires. Under ~15 min is best-effort "
                  "(Android may delay it while the phone is idle).",
    )
    repeat_count = models.PositiveIntegerField(
        default=0,
        help_text="For 'Repeat N times': how many times to fire in total, then stop.",
    )
    is_active = models.BooleanField(default=True)

    # ---- Server-send state (delivery="cron" only; device rows keep the defaults) ----
    status = models.CharField(max_length=10, choices=REMINDER_STATUS_CHOICES, default="pending")
    claimed_at = models.DateTimeField(
        null=True, blank=True,
        help_text="When a cron run claimed this row — used to reap sends that died mid-flight.",
    )
    sent_at = models.DateTimeField(null=True, blank=True, help_text="When the push actually went out.")
    success_count = models.IntegerField(default=0)
    fail_count = models.IntegerField(default=0)
    attempts = models.PositiveIntegerField(default=0, help_text="Dispatch attempts, including retries.")
    fires_done = models.PositiveIntegerField(default=0, help_text="Sends completed so far (Repeat N times).")
    last_error = models.TextField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-scheduled_at"]
        indexes = [
            models.Index(fields=["account", "is_active"]),
            # The cron dispatcher's due-query, run on every tick.
            models.Index(fields=["delivery", "status", "scheduled_at"]),
        ]

    def next_occurrence(self, after):
        """The next fire time strictly after `after`, or None if this was the last one.

        Used by the cron dispatcher to re-arm a recurring push once it has been sent, and to
        skip past occurrences missed while the cron was down.
        """
        if self.recurrence == "daily":
            step = timedelta(days=1)
        elif self.recurrence == "interval" and self.repeat_interval_seconds > 0:
            if self.repeat_count and self.fires_done >= self.repeat_count:
                return None
            step = timedelta(seconds=self.repeat_interval_seconds)
        else:  # "once", or an interval row with no usable interval
            return None
        nxt = self.scheduled_at
        while nxt <= after:
            nxt += step
        return nxt

    def __str__(self):
        target = self.account.login_label if self.account else "all accounts"
        return f"{self.title} → {target} @ {self.scheduled_at:%Y-%m-%d %H:%M}"


class AppReminderReceipt(models.Model):
    """Per-device delivery receipt for a reminder, reported back by the app.

    `synced_at` = the device downloaded/scheduled the reminder; `fired_at` = the device actually
    showed the notification. One row per (reminder, account, device), updated in place — so for a
    recurring reminder `fired_at` holds the LAST time it was shown.
    """

    reminder = models.ForeignKey(AppReminder, on_delete=models.CASCADE, related_name="receipts")
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, null=True, related_name="reminder_receipts")
    device_id = models.CharField(max_length=255)
    synced_at = models.DateTimeField(null=True, blank=True)
    fired_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["reminder", "account", "device_id"], name="unique_reminder_receipt",
            ),
        ]

    def __str__(self):
        return f"{self.reminder_id} · {self.device_id[:8]}…"


# =============== Cron job lock ===============
class CronLock(models.Model):
    """A named, self-expiring lock so two overlapping cron calls can't run the same job.

    Deliberately DB-backed rather than cache-backed: there's no shared CACHES backend configured,
    so Django falls back to per-process LocMemCache — a second worker would see an empty cache and
    take the lock anyway. `select_for_update()` is no help either (a no-op on SQLite), so the
    lock is taken with a conditional UPDATE, which *is* atomic on SQLite.
    """

    name = models.CharField(max_length=64, unique=True)
    locked_until = models.DateTimeField()
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def acquire(cls, name, ttl_seconds):
        """Take the lock, stealing it if the previous holder's TTL has lapsed. True if we got it."""
        now = timezone.now()
        until = now + timedelta(seconds=ttl_seconds)
        # Conditional UPDATE: succeeds only if the row exists AND is free/expired.
        if cls.objects.filter(name=name, locked_until__lt=now).update(locked_until=until):
            return True
        if cls.objects.filter(name=name).exists():
            return False  # held by a run that's still within its TTL
        try:
            cls.objects.create(name=name, locked_until=until)
            return True
        except IntegrityError:
            return False  # another worker created it a moment ago

    @classmethod
    def release(cls, name):
        cls.objects.filter(name=name).update(locked_until=timezone.now())

    def __str__(self):
        return f"{self.name} → {self.locked_until:%Y-%m-%d %H:%M:%S}"


CHAT_SENDER_CHOICES = [
    ("user", "User"),
    ("admin", "Admin"),
]


class AppChatMessage(models.Model):
    """One message in the private user↔admin chat thread.

    Each account has a single conversation with "the admin" (support). `sender` says who wrote it.
    The app polls/sends via a web chat page; the admin reads and replies from /mobile/chats.
    """

    account = models.ForeignKey(
        AppAccount, on_delete=models.CASCADE, related_name="chat_messages",
    )
    sender = models.CharField(max_length=10, choices=CHAT_SENDER_CHOICES)
    body = models.TextField()  # may be "" when the message is just a picture
    created_at = models.DateTimeField(auto_now_add=True)
    read_by_user = models.BooleanField(default=False)
    read_by_admin = models.BooleanField(default=False)
    # A picture with the message (user, 2 Dec 2026). Uploaded straight to Cloudinary (<base>/chat/<account id>) from
    # the phone or the console with a server-signed upload; Cloudinary's answer is signature-checked before it's
    # stored here. Blank = text only. See chat_api.py.
    image_url = models.URLField(max_length=1000, blank=True, default="")
    image_public_id = models.CharField(max_length=255, blank=True, default="")
    image_width = models.PositiveIntegerField(null=True, blank=True)
    image_height = models.PositiveIntegerField(null=True, blank=True)
    # The support agent who wrote an admin-side message (blank = the admin console, or the user's own message).
    author = models.ForeignKey(AppAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    edited_at = models.DateTimeField(null=True, blank=True)  # its words were changed (shows "edited")

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["account", "created_at"]),
        ]

    def __str__(self):
        return f"{self.account.login_label} · {self.sender} · {self.body[:24]}"


# =============== Browser sync (a signed-in user's own Normal-section data) ===============
SYNC_KINDS = [
    ("bookmark", "Bookmark"),
    ("history", "History"),
    ("shortcut", "Home shortcut"),
    ("setting", "Setting"),
    ("tabs", "Open tabs (one row per device)"),
]


class SyncItem(models.Model):
    """One synced browser item. Keyed by (account, kind, key) where `key` is the app's own stable id
    (a UUID for bookmarks/history/shortcuts, the setting name, or the device id for 'tabs').

    The latest change wins: an incoming change applies only if its `updated_ms` (the phone's clock
    when the user made the change) is newer. Deletions are kept as tombstones (`deleted`) so they
    reach every device; `changed_at` is the server time used as the sync cursor."""

    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="sync_items")
    kind = models.CharField(max_length=10, choices=SYNC_KINDS)
    key = models.CharField(max_length=128)
    data = models.JSONField(default=dict, blank=True)
    updated_ms = models.BigIntegerField(default=0)
    deleted = models.BooleanField(default=False)
    device_id = models.CharField(max_length=255, blank=True, default="")  # last writer
    changed_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        ordering = ["changed_at"]
        constraints = [
            models.UniqueConstraint(fields=["account", "kind", "key"], name="uniq_sync_item"),
        ]
        indexes = [models.Index(fields=["account", "changed_at"])]

    def __str__(self):
        return f"{self.account_id} · {self.kind} · {self.key[:12]}"


# =============== Home shortcuts (the app's home page, for everyone) ===============
class ShortcutCategory(models.Model):
    """A group of home-page shortcuts ("News", "Shopping"), in `position` order. Hidden ones aren't sent."""
    name = models.CharField(max_length=60, unique=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "name"]

    def save(self, *args, **kwargs):
        self.name = (self.name or "").strip()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class HomeShortcut(models.Model):
    """One shortcut on every user's home page, signed in or not. The app fetches the site's icon itself."""
    category = models.ForeignKey(ShortcutCategory, on_delete=models.CASCADE, related_name="shortcuts")
    title = models.CharField(max_length=80)
    url = models.URLField(max_length=500)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    # On: the app puts a SyncUp page token on this website — the user's (signed in) or the phone's
    # (signed out) — so the site can push to them. Off by default (see site_tokens.py).
    give_token = models.BooleanField(
        default=False, help_text="Give this website a SyncUp token (window.SyncUp.token).",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "title"]
        constraints = [
            # One address once per category: bulk add updates the title of an address it already has.
            models.UniqueConstraint(fields=["category", "url"], name="uniq_home_shortcut_category_url"),
        ]

    def save(self, *args, **kwargs):
        self.title = (self.title or "").strip()
        self.url = (self.url or "").strip()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} ({self.category})"


# =============== Page tokens (window.SyncUp.token) — one per website ===============
class AppSiteToken(models.Model):
    """The page token one website gets for one user (signed in) or one phone (signed out). A
    different random value per website, so two sites can't tell they have the same user; deleting a
    site's rows resets them (the app fetches fresh ones on its next sync). Only websites switched on
    in admin (a SyncUp link or a home shortcut with give_token) ever get one — see site_tokens.py."""
    token = models.CharField(max_length=64, unique=True)
    host = models.CharField(max_length=255, db_index=True)
    account = models.ForeignKey(
        AppAccount, on_delete=models.CASCADE, null=True, blank=True, related_name="site_tokens",
    )
    device = models.ForeignKey(
        AppDevice, on_delete=models.CASCADE, null=True, blank=True, related_name="site_tokens",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["host"]
        constraints = [
            models.UniqueConstraint(fields=["host", "account"], condition=models.Q(account__isnull=False),
                                    name="uniq_site_token_host_account"),
            models.UniqueConstraint(fields=["host", "device"], condition=models.Q(device__isnull=False),
                                    name="uniq_site_token_host_device"),
        ]

    def __str__(self):
        who = self.account.login_label if self.account_id else "phone"
        return f"{self.host} · {who}"


# =============== Notifications page: who has read which push ===============
class AppNotificationRead(models.Model):
    """One push (Push Log row) read by one person — or, signed out, one phone. The app's
    Notifications page shows a push under New until a row exists here. Rows go with their push when
    the cleanup job deletes old logs."""
    log = models.ForeignKey(AppNotificationLog, on_delete=models.CASCADE, related_name="reads")
    account = models.ForeignKey(
        AppAccount, on_delete=models.CASCADE, null=True, blank=True, related_name="notification_reads",
    )
    device = models.ForeignKey(
        AppDevice, on_delete=models.CASCADE, null=True, blank=True, related_name="notification_reads",
    )
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["log", "account"], condition=models.Q(account__isnull=False),
                                    name="uniq_notification_read_account"),
            models.UniqueConstraint(fields=["log", "device"], condition=models.Q(device__isnull=False),
                                    name="uniq_notification_read_device"),
        ]
        indexes = [models.Index(fields=["account", "log"]), models.Index(fields=["device", "log"])]

    def __str__(self):
        return f"#{self.log_id} read"


# =============== Channels: the admin's own checked list (channel_lists.py, channels_admin.py) ===============
class ChannelSource(models.Model):
    """A playlist link the admin read into Channels, and how the last read went."""

    url = models.CharField(max_length=1000, unique=True)
    found = models.PositiveIntegerField(default=0)
    added = models.PositiveIntegerField(default=0)
    left_out_sports = models.PositiveIntegerField(default=0)
    left_out_headers = models.PositiveIntegerField(default=0)
    last_read_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.url


class LiveChannel(models.Model):
    """One stream, once: `url_hash` keeps a link read twice from adding it twice. Only the admin changes
    `status`, by testing it by hand; a Removed row stays so reading its link again doesn't bring it back."""

    NEW = "new"
    OK = "ok"
    REMOVED = "removed"
    STATUS = [(NEW, "Not checked"), (OK, "Working"), (REMOVED, "Removed")]

    url_hash = models.CharField(max_length=64, unique=True)
    url = models.TextField()
    name = models.CharField(max_length=200)
    group = models.CharField(max_length=80, blank=True, default="", db_index=True)
    language = models.CharField(max_length=40, blank=True, default="", db_index=True)
    tvg_id = models.CharField(max_length=120, blank=True, default="")
    logo = models.TextField(blank=True, default="")
    status = models.CharField(max_length=10, choices=STATUS, default=NEW, db_index=True)
    source = models.ForeignKey(ChannelSource, null=True, blank=True, on_delete=models.SET_NULL, related_name="channels")
    checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ChannelLink(models.Model):
    """The one private link to the Working channels. One row, made on first use. `opens` counts every
    request to the current link; New link starts it again at 0."""

    token = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=60, default="SyncUp Channels")
    opens = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    @classmethod
    def load(cls):
        import secrets
        return cls.objects.first() or cls.objects.create(token=secrets.token_urlsafe(16))

    def __str__(self):
        return self.name


class DnsService(models.Model):
    """A DNS service phones can choose for browsing in SyncUp. Listed on every phone, turned off until the
    person chooses it; the server is never told who uses what. Hidden ones leave the phones' lists."""
    name = models.CharField(max_length=60)
    address = models.CharField(max_length=200, unique=True, help_text="https://…/dns-query, a DNS hostname or an IP address")
    description = models.CharField(max_length=120, blank=True, help_text="What it does, in a few words")
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self):
        return self.name


class TvApk(models.Model):
    """An APK of SyncUp for TVs without the Play Store (tv_apk.py; user, 20 Dec 2026): uploaded in admin → TV app,
    offered at /tv. The file is in MEDIA_ROOT/tv_apk; one is the current one."""
    file_name = models.CharField(max_length=120)
    version_name = models.CharField(max_length=20)
    version_code = models.PositiveIntegerField()
    size = models.BigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, unique=True)
    cert = models.CharField(max_length=100, help_text="SHA-256 of the signing certificate")
    note = models.CharField(max_length=200, blank=True)
    is_current = models.BooleanField(default=False)
    downloads = models.PositiveIntegerField(default=0)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"SyncUp {self.version_name} ({self.version_code})"


class CloudFolder(models.Model):
    """A folder someone made in their own Cloudinary space (app → Tools → Cloudinary). Cloudinary only keeps
    folders that hold files, and this server can't ask it anyway, so empty folders are kept here."""
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="cloud_folders")
    path = models.CharField(max_length=500, help_text="Full Cloudinary path, e.g. syncup/accounts/12/Trips")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("account", "path")]
        ordering = ["path"]

    def __str__(self):
        return self.path


class CloudFile(models.Model):
    """A file in someone's own Cloudinary folder (<CLOUDINARY_FOLDER>/accounts/<id>/...). This server can't
    reach Cloudinary, so it keeps its own list: the phone reports each upload (its signature is checked),
    delete and rename. "Own folder" people see their folder from here. The account deleted: `account` goes
    blank and the file waits for an Everything admin's app to delete it from Cloudinary (owner_id stays)."""
    account = models.ForeignKey(
        AppAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name="cloud_files",
    )
    owner_id = models.PositiveIntegerField(db_index=True, help_text="The account whose folder it's in")
    resource_type = models.CharField(max_length=10)  # image | video | raw
    public_id = models.CharField(max_length=500)
    folder = models.CharField(max_length=500, db_index=True)
    name = models.CharField(max_length=255)
    format = models.CharField(max_length=20, blank=True)
    bytes = models.BigIntegerField(default=0)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    duration = models.FloatField(null=True, blank=True)
    version = models.CharField(max_length=20, blank=True)
    url = models.URLField(max_length=1000)
    uploaded_by = models.ForeignKey(
        AppAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("resource_type", "public_id")]
        ordering = ["-created_at"]

    def __str__(self):
        return self.public_id


class CloudUsage(models.Model):
    """How much of the Cloudinary plan is used (app → Tools → Cloud). This server can't ask Cloudinary, so an
    Everything admin's app reports it whenever it opens Cloud; everyone sees it next to their own use. One row."""
    plan = models.CharField(max_length=60, blank=True)
    used_bytes = models.BigIntegerField(default=0)
    total_bytes = models.BigIntegerField(default=0)
    storage_bytes = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.plan or 'Cloudinary'}: {self.used_bytes} of {self.total_bytes}"


# --------------------------------------------------------------------------- #
# Pesu — anonymous chat (user, 2 Dec 2026; SyncHub's J6 made native). See mobileapi/pesu.py.
# --------------------------------------------------------------------------- #
PESU_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # no 0/O, 1/I/L: read aloud without mistakes


def new_pesu_code():
    return "".join(secrets.choice(PESU_CODE_ALPHABET) for _ in range(8))


class PesuUser(models.Model):
    """One person on Pesu. `code` is the anonymous ID people share (shown ABCD-EFGH). Signed out, the phone proves
    who it is with a secret key (only its hash is kept); signed in, the person IS their account's Pesu user
    (`account`) and the sign-in token is enough — every phone on that account has the same ID."""
    code = models.CharField(max_length=8, unique=True, default=new_pesu_code)
    key_hash = models.CharField(max_length=64, blank=True, default="")
    account = models.OneToOneField(AppAccount, null=True, blank=True, on_delete=models.CASCADE, related_name="pesu")
    # The install that made it (pushes to a signed-out phone; a ban sticks to that phone).
    device = models.ForeignKey(AppDevice, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    name = models.CharField(max_length=40, blank=True, default="")
    requests_first = models.BooleanField(default=False, help_text="New people must send a request first.")
    findable = models.BooleanField(default=True, help_text="Signed-in people can find them by email or phone.")
    adult_at = models.DateTimeField(null=True, blank=True,
                                    help_text="Said they are 18 or over and agreed to the terms. Empty: an ID made with "
                                              "the account (3 Dec 2026), not taken up yet.")
    created_at = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now, db_index=True)
    banned_at = models.DateTimeField(null=True, blank=True)
    ban_reason = models.CharField(max_length=200, blank=True, default="")
    # Battery sharing (user, 12 Dec 2026 — talk_battery.py): off ("") until they turn it on; "people" = their People
    # connections, "chats" = anyone with a Talk chat with them. Only the level and charging are kept.
    battery_share = models.CharField(max_length=8, blank=True, default="")
    battery_level = models.PositiveSmallIntegerField(null=True, blank=True)
    battery_charging = models.BooleanField(default=False)
    battery_at = models.DateTimeField(null=True, blank=True)
    # The last "send your battery now" push (someone opened their chat) — at most one every 10 minutes.
    battery_ping_at = models.DateTimeField(null=True, blank=True)
    # Talk on the web (talk_web.py): a linked browser logs out after this many days without use; 0 = never by itself.
    web_stay_days = models.PositiveSmallIntegerField(default=30)
    # Locked chats (user, 12 Dec 2026 — talk_lock.py): Talk's own PIN (a password hash; empty = none set), apart from
    # SyncUp's App lock. The phone may open them with the fingerprint instead; the web asks for this PIN.
    lock_pin = models.CharField(max_length=128, blank=True, default="")
    # Who can call me (talk_calls.py): "" = everyone I chat with, "people" = my People connections, "off" = nobody.
    calls_from = models.CharField(max_length=8, blank=True, default="")

    def __str__(self):
        return self.shown_code

    @property
    def shown_code(self):
        return f"{self.code[:4]}-{self.code[4:]}"

    @staticmethod
    def hash_key(key):
        return hashlib.sha256(key.encode()).hexdigest()


class TalkWebLink(models.Model):
    """Talk on a computer (user, 12 Dec 2026 — talk_web.py): a browser at /talk shows a QR and a code (both the same
    one-time [code], 2 minutes); the person's phone scans or types it in Talk → Linked devices and must Approve. Then
    the browser's own secret (only its hash is kept) is a Talk sign-in for [user] until logged out, or until it isn't
    used for the user's web_stay_days."""
    STATES = [("waiting", "Waiting for a phone"), ("asked", "Asked on a phone"), ("linked", "Linked"),
              ("denied", "Denied"), ("gone", "Logged out")]
    token_hash = models.CharField(max_length=64, unique=True)
    code = models.CharField(max_length=8, db_index=True)
    code_expires_at = models.DateTimeField()
    state = models.CharField(max_length=8, choices=STATES, default="waiting")
    user = models.ForeignKey("PesuUser", null=True, blank=True, on_delete=models.CASCADE, related_name="web_links")
    browser = models.CharField(max_length=60, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    asked_at = models.DateTimeField(null=True, blank=True)
    linked_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.browser or 'Browser'} ({self.state})"


class PesuChat(models.Model):
    """A chat between two people. `a` started it. A "request" waits for `b` to accept (their setting, or found by
    email / phone); "declined" stays so `a` can see it wasn't taken up. Read marks are message ids."""
    STATES = [("request", "Request"), ("open", "Open"), ("declined", "Declined")]
    a = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    b = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    state = models.CharField(max_length=10, choices=STATES, default="open")
    via = models.CharField(max_length=6, default="id")  # "id" or "find" (email / phone)
    created_at = models.DateTimeField(default=timezone.now)
    last_at = models.DateTimeField(default=timezone.now, db_index=True)
    a_read = models.BigIntegerField(default=0)
    b_read = models.BigIntegerField(default=0)
    a_hidden = models.BooleanField(default=False)  # taken off their list (back with the next message)
    b_hidden = models.BooleanField(default=False)
    # Clear chat (user, 12 Dec 2026): that side no longer has the messages up to this id; the other side keeps theirs
    # until they clear (or delete) too — then the messages both cleared go, with their uploads.
    a_cleared = models.BigIntegerField(default=0)
    b_cleared = models.BigIntegerField(default=0)
    # Locked by that side (talk_lock.py): kept out of the list until unlocked with the PIN; notices say only
    # "1 new message".
    a_locked = models.BooleanField(default=False)
    b_locked = models.BooleanField(default=False)
    # `b` has written here or accepted it (`a` started it): only then may `a` call them (talk_calls.py).
    b_wrote = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["a", "b"])]

    def __str__(self):
        return f"{self.a} ↔ {self.b}"

    def side(self, user):
        return "a" if self.a_id == user.id else "b"

    def peer(self, user):
        return self.b if self.a_id == user.id else self.a


class PesuMessage(models.Model):
    """One message: text and/or one Cloudinary upload (image, video or audio) checked to be in the sender's folder."""
    chat = models.ForeignKey(PesuChat, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    text = models.TextField(blank=True, default="")
    media_kind = models.CharField(max_length=6, blank=True, default="")  # image / video / audio
    media_url = models.CharField(max_length=1000, blank=True, default="")
    media_public_id = models.CharField(max_length=255, blank=True, default="")
    media_width = models.PositiveIntegerField(null=True, blank=True)
    media_height = models.PositiveIntegerField(null=True, blank=True)
    media_seconds = models.FloatField(null=True, blank=True)
    # A file (kind "file", any type): its name and size as sent.
    media_name = models.CharField(max_length=120, blank=True, default="")
    media_bytes = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    edited_at = models.DateTimeField(null=True, blank=True)  # its words were changed (shows "edited")
    # Talk extras (user, 11 Dec 2026): the message it answers (its id, kept as a number so the quote can say the
    # original is gone), "deleted" once that original was deleted; a GIF (a picture or a looping silent MP4).
    reply_id = models.BigIntegerField(null=True, blank=True)
    reply_gone = models.CharField(max_length=8, blank=True, default="")
    media_gif = models.BooleanField(default=False)
    # The other person deleted it on their side (user, 11 Dec 2026): gone from their chat; the sender keeps it with a
    # small "Deleted by …" under it. The sender deleting it too removes it for good.
    peer_deleted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.sender}: {self.text[:40] or self.media_kind}"


class TalkCall(models.Model):
    """One voice or video call in a Talk chat (user, 1 Jan 2027 — talk_calls.py): who rang whom and how it went. The
    sound and picture never come here; the line in the chat ("Voice call · 3:12") is an ordinary message."""
    STATES = [("ringing", "Ringing"), ("answered", "In the call"), ("declined", "Declined"), ("missed", "No answer"),
              ("cancelled", "Cancelled"), ("ended", "Ended"), ("busy", "Busy")]
    token = models.CharField(max_length=40, unique=True)
    chat = models.ForeignKey(PesuChat, on_delete=models.CASCADE, related_name="calls")
    caller = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    callee = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    video = models.BooleanField(default=False)
    direct = models.BooleanField(default=False, help_text="Connected in People: the two devices may connect directly.")
    state = models.CharField(max_length=10, choices=STATES, default="ringing", db_index=True)
    # Which of each person's devices has the call (a random name each device gives itself per call).
    caller_client = models.CharField(max_length=40, blank=True, default="")
    callee_client = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    beat_at = models.DateTimeField(null=True, blank=True)  # the devices say once a minute that it's still going
    ended_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.caller} → {self.callee} ({self.state})"


class SupportCall(models.Model):
    """One voice or video call between a person and SyncUp Support (user, 1 Jan 2027 — support_calls.py): in the chat
    with admin, for any account, in Talk or not. Support is the admin portal and every support agent's phone; the first
    of them to answer has it. The line in the chat is an ordinary message."""
    token = models.CharField(max_length=40, unique=True)
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="support_calls")
    from_support = models.BooleanField(default=False, help_text="Support called the person.")
    # Who of support has it: an agent's account, or a name in the admin portal.
    agent = models.ForeignKey(AppAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    console = models.CharField(max_length=150, blank=True, default="")
    # Who of support said no while it rang ("a<account id>", "c<portal name>"): it rings on for the others.
    passed = models.JSONField(default=list, blank=True)
    video = models.BooleanField(default=False)
    state = models.CharField(max_length=10, choices=TalkCall.STATES, default="ringing", db_index=True)
    caller_client = models.CharField(max_length=40, blank=True, default="")
    callee_client = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    beat_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{'Support → ' + str(self.account) if self.from_support else str(self.account) + ' → Support'} ({self.state})"


class PesuReaction(models.Model):
    """One person's reaction to a 1:1 Talk message (user, 11 Dec 2026): one emoji per person per message."""
    message = models.ForeignKey(PesuMessage, on_delete=models.CASCADE, related_name="reactions")
    user = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    emoji = models.CharField(max_length=32)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("message", "user")]


class PesuBlock(models.Model):
    by = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="blocks")
    who = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("by", "who")]


class PesuReport(models.Model):
    """A chat someone reported — the only chats the admin can read. `snapshot` keeps its last messages as they were
    when reported, so it can still be judged if the other person deletes it."""
    REASONS = [
        ("spam", "Spam or scam"), ("abuse", "Harassment or hate"), ("sexual", "Sexual content"),
        ("child", "A child may be at risk"), ("threat", "Threats or violence"), ("other", "Something else"),
    ]
    STATUSES = [("open", "Open"), ("dismissed", "Dismissed"), ("banned", "Banned")]
    chat = models.ForeignKey(PesuChat, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # A People group's Talk chat that was reported (Talk → Groups); its snapshot holds the group's last messages.
    group = models.ForeignKey("PeopleGroup", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    by = models.ForeignKey(PesuUser, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    who = models.ForeignKey(PesuUser, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    by_code = models.CharField(max_length=8, blank=True, default="")
    who_code = models.CharField(max_length=8, blank=True, default="")
    reason = models.CharField(max_length=10, choices=REASONS, default="other")
    note = models.TextField(blank=True, default="")
    snapshot = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default="open", db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_reason_display()}: {self.who_code}"


def new_drop_code():
    return "".join(secrets.choice(PESU_CODE_ALPHABET) for _ in range(6))


class ShareDrop(models.Model):
    """Share across the internet (user, 2 Dec 2026): one file uploaded to Cloudinary for someone else to fetch — by
    its CODE (6 letters/digits, shown ABC-DEF), or sent to the person's own other device through SyncUp Live. Gone
    after a day (cleanup removes the upload too)."""
    code = models.CharField(max_length=6, unique=True, default=new_drop_code)
    resource_type = models.CharField(max_length=6)  # image / video / raw
    public_id = models.CharField(max_length=255)
    url = models.CharField(max_length=1000)
    name = models.CharField(max_length=120)
    size = models.BigIntegerField(default=0)
    mime = models.CharField(max_length=100, blank=True, default="")
    account = models.ForeignKey(AppAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    device = models.ForeignKey(AppDevice, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    downloads = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return f"{self.shown_code} {self.name}"

    @property
    def shown_code(self):
        return f"{self.code[:3]}-{self.code[3:]}"


# --------------------------------------------------------------------------- #
# People (user, 3 Dec 2026; mockup AG-PROJ04 docs/mockup/syncup-people.html): connections (one to one), groups with an
# Owner and Members, lists shared into "spaces" with a role, to-dos given to someone, and Split ledgers. Signed in only.
# Everything is a hard delete. See mobileapi/people.py.
# --------------------------------------------------------------------------- #
PEOPLE_MAX_MEMBERS = 20
PEOPLE_MAX_GROUPS = 30


def new_people_code():
    """A People code (shown SYNC-ABCD-EFGH, like a Talk ID): never the same as a Talk ID, so search can tell them apart."""
    for _ in range(20):
        code = new_pesu_code()
        if not (PesuUser.objects.filter(code=code).exists() or PeopleProfile.objects.filter(code=code).exists()
                or PeopleGroup.objects.filter(code=code).exists()):
            return code
    return new_pesu_code()


class PeopleProfile(models.Model):
    """An account's own People settings and its connect code ("Connect with me": SYNC-…, a QR, a link)."""
    account = models.OneToOneField(AppAccount, on_delete=models.CASCADE, related_name="people_profile")
    code = models.CharField(max_length=8, unique=True, default=new_people_code)
    # To-dos and reminders others give me land straight in my To-do — except from the people in ask_first
    # (account ids), whose wait on top of To-do; with auto_accept off, everyone's wait.
    auto_accept = models.BooleanField(default=True)
    ask_first = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"People · {self.account_id}"


class PeopleConnection(models.Model):
    """Two people connected one to one: [a] asked (with [b]'s code, or from a group), [b] accepts. Each side's label
    ("Husband") is private to them. Being in the same group doesn't connect two people."""
    STATES = [("request", "Request"), ("open", "Connected")]
    a = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    b = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    state = models.CharField(max_length=8, choices=STATES, default="request")
    via = models.CharField(max_length=6, default="code")  # "code" (their SYNC code / QR / link) or "group"
    a_label = models.CharField(max_length=30, blank=True, default="")
    b_label = models.CharField(max_length=30, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["a", "b"], name="uniq_people_connection")]

    def __str__(self):
        return f"{self.a_id} ↔ {self.b_id} ({self.state})"

    def other(self, account_id):
        return self.b_id if self.a_id == account_id else self.a_id


class PeopleGroup(models.Model):
    """A group (Family, Friends, Trip): one Owner, up to PEOPLE_MAX_MEMBERS members. Its code lets someone join
    (the Owner shares it). Deleting it — or its Owner's account without handing it over — removes its members,
    ledger and Talk group chat for everyone."""
    name = models.CharField(max_length=40)
    icon = models.CharField(max_length=12, default="home")
    colour = models.CharField(max_length=12, default="orange")
    owner = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    code = models.CharField(max_length=8, unique=True, default=new_people_code)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.name


class PeopleMember(models.Model):
    """Someone in a group (the Owner too). Their Talk group chat read mark and mute live here."""
    group = models.ForeignKey(PeopleGroup, on_delete=models.CASCADE, related_name="members")
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="people_memberships")
    joined_at = models.DateTimeField(default=timezone.now)
    talk_read = models.BigIntegerField(default=0)
    talk_muted = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["group", "account"], name="uniq_people_member")]


class PeopleInvite(models.Model):
    """The Owner invited one of their connections into the group; it waits in that person's Requests."""
    group = models.ForeignKey(PeopleGroup, on_delete=models.CASCADE, related_name="invites")
    account = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    by = models.ForeignKey(AppAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["group", "account"], name="uniq_people_invite")]


class PeopleAsk(models.Model):
    """"Ask to see": [by] asks to see [to]'s calendar; [to] picks the lists and how much (or declines)."""
    by = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    to = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["by", "to"], name="uniq_people_ask")]


class SharedSpace(models.Model):
    """One shared list — a Calendar / To-do list ("tasklist"), a Shopping list ("shoplist") or a Cycle diary
    ("cycle", connections only, read-only) — with its items: ONE
    copy for everyone it's shared with (SpaceItem). Made when its owner first shares it; when the last share goes,
    its items move back into the owner's own sync and the space is deleted."""
    owner = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="spaces")
    kind = models.CharField(max_length=10)  # tasklist / shoplist
    list_key = models.CharField(max_length=128)
    name = models.CharField(max_length=80, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "kind", "list_key"], name="uniq_shared_space")]

    def __str__(self):
        return f"{self.owner_id} · {self.kind} · {self.name or self.list_key}"


class SpaceShare(models.Model):
    """Who a space is shared with: a group (everyone in it) or one account — a connection, or ([via] a group) one
    member's own role in that group's share. Roles: busy (calendars: times only), view, edit; "none" = left out."""
    ROLES = [("busy", "Busy only"), ("view", "Viewer"), ("edit", "Editor"), ("dates", "Cycle: dates only"),
             ("all", "Cycle: everything"), ("none", "Not shared")]
    space = models.ForeignKey(SharedSpace, on_delete=models.CASCADE, related_name="shares")
    group = models.ForeignKey(PeopleGroup, null=True, blank=True, on_delete=models.CASCADE, related_name="space_shares")
    account = models.ForeignKey(AppAccount, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    via = models.ForeignKey(PeopleGroup, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    role = models.CharField(max_length=5, choices=ROLES, default="view")
    created_at = models.DateTimeField(default=timezone.now)


class SpaceItem(models.Model):
    """One item of a shared list (the list itself, a to-do, a thing to buy). The latest change wins, like SyncItem;
    deletions are tombstones. [by] = who changed it last (Added by / Bought by)."""
    space = models.ForeignKey(SharedSpace, on_delete=models.CASCADE, related_name="items")
    kind = models.CharField(max_length=10)
    key = models.CharField(max_length=128)
    data = models.JSONField(default=dict, blank=True)
    updated_ms = models.BigIntegerField(default=0)
    deleted = models.BooleanField(default=False)
    by = models.ForeignKey(AppAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    device_id = models.CharField(max_length=255, blank=True, default="")
    changed_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["space", "kind", "key"], name="uniq_space_item")]
        indexes = [models.Index(fields=["space", "changed_at"])]


class PeopleAssignment(models.Model):
    """A to-do or reminder [by] gave [to]. Accepted (straight away with auto-accept), it is a to-do in [to]'s own
    To-do (SyncItem task "as-<id>") — its In progress / Done come back here for the giver. [giver_key] is the giver's
    own to-do it came from."""
    STATES = [("waiting", "Waiting"), ("accepted", "Accepted"), ("declined", "Declined")]
    by = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    to = models.ForeignKey(AppAccount, on_delete=models.CASCADE, related_name="+")
    group = models.ForeignKey(PeopleGroup, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    giver_key = models.CharField(max_length=128, blank=True, default="")
    task = models.JSONField(default=dict, blank=True)
    state = models.CharField(max_length=8, choices=STATES, default="waiting")
    auto = models.BooleanField(default=False)
    progress_ms = models.BigIntegerField(default=0)
    progress_via = models.CharField(max_length=10, blank=True, default="")
    done_ms = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    accepted_at = models.DateTimeField(null=True, blank=True)

    @property
    def key(self):
        return f"as-{self.pk}"


class LedgerEntry(models.Model):
    """One line of a Split ledger — a group's, or two connections' — in paise (₹ only). An expense: [paid_by] paid
    [paise], split as [shares] ([{"id", "name", "paise"}]). A payment ("Mark paid"): [paid_by] paid [shares][0]."""
    KINDS = [("expense", "Expense"), ("payment", "Payment")]
    group = models.ForeignKey(PeopleGroup, null=True, blank=True, on_delete=models.CASCADE, related_name="ledger")
    connection = models.ForeignKey(PeopleConnection, null=True, blank=True, on_delete=models.CASCADE, related_name="ledger")
    kind = models.CharField(max_length=8, choices=KINDS, default="expense")
    title = models.CharField(max_length=80, blank=True, default="")
    paise = models.BigIntegerField(default=0)
    paid_by_id = models.IntegerField()
    paid_by_name = models.CharField(max_length=100, blank=True, default="")
    shares = models.JSONField(default=list, blank=True)
    by = models.ForeignKey(AppAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]


class PesuGroupMessage(models.Model):
    """A message in a People group's Talk chat (Talk → Groups). Same fields as a 1:1 message (PesuMessage)."""
    group = models.ForeignKey(PeopleGroup, on_delete=models.CASCADE, related_name="talk_messages")
    sender = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    text = models.TextField(blank=True, default="")
    media_kind = models.CharField(max_length=6, blank=True, default="")
    media_url = models.CharField(max_length=1000, blank=True, default="")
    media_public_id = models.CharField(max_length=255, blank=True, default="")
    media_width = models.PositiveIntegerField(null=True, blank=True)
    media_height = models.PositiveIntegerField(null=True, blank=True)
    media_seconds = models.FloatField(null=True, blank=True)
    media_name = models.CharField(max_length=120, blank=True, default="")
    media_bytes = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    # Talk extras (user, 11 Dec 2026): the message it answers (its id, kept as a number so the quote can say the
    # original is gone), "deleted" once that original was deleted; a GIF (a picture or a looping silent MP4).
    reply_id = models.BigIntegerField(null=True, blank=True)
    reply_gone = models.CharField(max_length=8, blank=True, default="")
    media_gif = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.group_id} · {self.sender}: {self.text[:40] or self.media_kind}"


class PesuGroupReaction(models.Model):
    """One member's reaction to a group chat message (same rules as PesuReaction)."""
    message = models.ForeignKey(PesuGroupMessage, on_delete=models.CASCADE, related_name="reactions")
    user = models.ForeignKey(PesuUser, on_delete=models.CASCADE, related_name="+")
    emoji = models.CharField(max_length=32)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("message", "user")]


class OwnSong(models.Model):
    """One of the admin's own songs (2026-12-05): uploaded in Media → Cloudinary → Own Songs, streamed by every SyncUp
    phone in Music → Online (signed in or not). The MP3 sits at Cloudinary exactly as uploaded (never re-encoded);
    its tags were read in the admin's browser at upload. The listening counts come from the phones' reports
    (own_songs.played): no account, no phone ID — just the song, "first time on this phone" and "reached the end"."""
    public_id = models.CharField(max_length=500, unique=True, help_text="The MP3 at Cloudinary (resource type video)")
    version = models.CharField(max_length=20, blank=True)
    url = models.URLField(max_length=1000, help_text="Cloudinary's address of the MP3")
    bytes = models.BigIntegerField(default=0)
    cover_public_id = models.CharField(max_length=500, blank=True)
    cover_url = models.URLField(max_length=1000, blank=True)
    title = models.CharField(max_length=255)
    artist = models.CharField(max_length=255, blank=True)
    album = models.CharField(max_length=255, blank=True)
    genre = models.CharField(max_length=100, blank=True)
    year = models.CharField(max_length=10, blank=True)
    duration_ms = models.PositiveIntegerField(default=0)
    lyrics = models.CharField(max_length=10, blank=True, help_text='"timed", "plain" or blank')
    file_name = models.CharField(max_length=255, blank=True)
    # Released or Demos (2026-12-05): its Cloudinary folder is songs/released or songs/demos; the admin moves it
    # with Move, or on Cloudinary's website (the Own Songs page catches up, own_songs.sync_sets).
    song_set = models.CharField(max_length=10, default="released", db_index=True,
                                choices=[("released", "Released"), ("demos", "Demos")])
    # Listening (user, 2026-12-05), from the phones: a play = 30 s listened (or the whole song if it's shorter), every
    # time, offline ones too (sent when back online); listeners = phones that played it (each counted once);
    # finished = plays that reached the end. Per day in OwnSongDay.
    plays = models.PositiveIntegerField(default=0)
    listeners = models.PositiveIntegerField(default=0)
    finished = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.title} · {self.artist}" if self.artist else self.title


class OwnSongDay(models.Model):
    """One own song's listening on one day (the server's time zone; offline plays land on the day they were heard)."""
    song = models.ForeignKey(OwnSong, on_delete=models.CASCADE, related_name="days")
    day = models.DateField()
    plays = models.PositiveIntegerField(default=0)
    listeners = models.PositiveIntegerField(default=0)
    finished = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["song", "day"], name="own_song_day_unique")]
        ordering = ["-day"]

    def __str__(self):
        return f"{self.song_id} · {self.day}: {self.plays}"
