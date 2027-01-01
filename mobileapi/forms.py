"""Forms for the HTML admin screens (styled by static/css/app.css, matching the syncup app)."""
import json
import re
from datetime import datetime
from datetime import timezone as dt_timezone

from django import forms
from django.utils import timezone

from .identity import normalize_email, normalize_phone, normalize_username
from .models import AppAccount, AppConfig, AppLink, AppReminder, HomeShortcut, ShortcutCategory


def _style(fields):
    """Give every widget the app.css class: text inputs, selects and textareas get "input".
    Checkboxes get none; templates wrap them in a .switch or .check label."""
    for field in fields.values():
        if isinstance(field.widget, forms.CheckboxInput):
            continue
        css = field.widget.attrs.get("class", "")
        field.widget.attrs["class"] = (css + " input").strip()


class AppAccountForm(forms.ModelForm):
    new_password = forms.CharField(
        label="Password",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="Set a password (required for a new account). Leave blank to keep the current one.",
    )
    # The switch shows what this user gets now. Saved as the admin's own choice only when it
    # differs from the automatic rule (partner users off, everyone else on); otherwise it stays
    # automatic, so a user a partner adds later still loses the general links.
    general_links_on = forms.BooleanField(label="General links", required=False)

    class Meta:
        model = AppAccount
        fields = ["name", "email", "phone", "username", "date_of_birth", "gender", "is_active", "admin_chat_mode",
                  "cloudinary_access"]
        widgets = {"date_of_birth": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self.fields)
        # A new account made here is given an email; an existing one only has to keep ONE sign-in
        # identifier, since a self sign-up or a partner-added user may have just a phone.
        self.fields["email"].required = not self.instance.pk
        self.fields["phone"].help_text = "Indian mobile number, e.g. 98765 43210 (optional)."
        self.fields["username"].help_text = "Optional. 3–30 letters, numbers, dots or underscores."
        self.fields["date_of_birth"].help_text = "Set by the person in the app (Talk is 18+). Change it only to correct a mistake."
        self.fields["gender"].help_text = "Cycle: male = a diary for someone they care for."
        self.partner_user = self.instance.is_partner_user()
        self.fields["general_links_on"].initial = self.instance.gets_general_links()
        if self.partner_user:
            help_text = ("Partner user: off by default, so they see only their partner links."
                         if self.instance.general_links is None else
                         "Partner user: you switched the general links on for them.")
        else:
            help_text = ("The admin's links for everyone, after their own links."
                         if self.instance.general_links is None else
                         "You switched the general links off for this user.")
        self.fields["general_links_on"].help_text = help_text
        # Cloudinary in the app (Tools → Cloud): a form sent without it keeps the account's current level.
        self.fields["cloudinary_access"].required = False

    def _identifier(self, field, normalizer):
        raw = self.cleaned_data.get(field)
        if not raw:
            return None
        value, err = normalizer(raw)
        if err:
            raise forms.ValidationError(err)
        return value

    def clean_email(self):
        return self._identifier("email", normalize_email)

    def clean_cloudinary_access(self):
        return self.cleaned_data.get("cloudinary_access") or (self.instance.cloudinary_access if self.instance.pk else "off") or "off"

    def clean_phone(self):
        return self._identifier("phone", normalize_phone)

    def clean_username(self):
        return self._identifier("username", normalize_username)

    def clean(self):
        data = super().clean()
        if not (data.get("email") or data.get("phone")):
            raise forms.ValidationError("An account needs an email or a phone number.")
        return data

    def clean_new_password(self):
        pw = self.cleaned_data.get("new_password")
        if not self.instance.pk and not pw:
            raise forms.ValidationError("A password is required for a new account.")
        if pw and len(pw) < 6:
            raise forms.ValidationError("Password must be at least 6 characters.")
        return pw

    def save(self, commit=True):
        account = super().save(commit=False)
        pw = self.cleaned_data.get("new_password")
        if pw:
            account.set_password(pw)
        on = self.cleaned_data.get("general_links_on", False)
        account.general_links = None if on == (not self.partner_user) else on
        if commit:
            account.save()
        return account


class AppLinkForm(forms.ModelForm):
    class Meta:
        model = AppLink
        fields = ["title", "url", "description", "icon", "color", "is_active", "give_token", "ua_append"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self.fields)
        self.fields["icon"].required = False


class GeneralLinkForm(forms.ModelForm):
    """A shared link with no account — in every phone's SyncUp section, signed in or not. With
    "Give SyncUp token" on, its website gets each user's (or, signed out, each phone's) own page
    token (see site_tokens.py)."""

    class Meta:
        model = AppLink
        fields = ["title", "url", "description", "icon", "color", "is_active", "give_token", "ua_append"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self.fields)
        self.fields["icon"].required = False


# The privacy policy's effective date is stored as the text the page shows ("4 November 2026"); it
# was typed freely before the date picker, so older wordings are read too.
PRIVACY_DATE_FORMATS = ("%d %B %Y", "%d %b %Y", "%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d/%m/%Y", "%d-%m-%Y")


def parse_privacy_date(text):
    """The stored effective date as a date, or None when it isn't one."""
    for fmt in PRIVACY_DATE_FORMATS:
        try:
            return datetime.strptime((text or "").strip(), fmt).date()
        except ValueError:
            continue
    return None


def privacy_date_text(day):
    return f"{day.day} {day:%B %Y}"


class AppConfigForm(forms.ModelForm):
    class Meta:
        model = AppConfig
        fields = [
            "min_supported_version",
            "android_package_name",
            "support_email",
            "support_phone",
            "privacy_company_name",
            "privacy_effective_date",
            "privacy_contact_email",
            "announcement_active",
            "announcement_title",
            "announcement_message",
            "announcement_fullscreen",
            "announcement_blocking",
            "chat_enabled",
            "support_calls",
            "signup_enabled",
            "cron_dispatch_interval_minutes",
            "cleanup_log_days",
            "cleanup_chat_days",
            "cleanup_unread_chat_days",
            "cleanup_inactive_device_days",
            "cleanup_done_reminder_days",
            "feature_flags",
        ]
        widgets = {
            "announcement_message": forms.Textarea(attrs={"rows": 3}),
            "feature_flags": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .app_versions import minimum_choices

        # Pick a release by the name people see ("7.1"); it's stored as its Play version code (9),
        # which is what the app compares.
        self.fields["min_supported_version"] = forms.TypedChoiceField(
            label="Minimum app version", coerce=int,
            choices=minimum_choices(self.instance.min_supported_version),
        )
        # A date picker, saved as the text the privacy page shows. Left empty, the saved text stays,
        # so an old wording the picker can't read never blocks saving the rest of the page.
        self.fields["privacy_effective_date"] = forms.DateField(
            label="Effective date", required=False,
            widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        )
        if not self.is_bound:
            self.initial["privacy_effective_date"] = parse_privacy_date(self.instance.privacy_effective_date)
        _style(self.fields)

    def clean_privacy_effective_date(self):
        day = self.cleaned_data.get("privacy_effective_date")
        return privacy_date_text(day) if day else self.instance.privacy_effective_date


# Advanced FCM (AndroidConfig) options exposed on the Push form. Blank/"—" = leave unset.
FCM_PRIORITY_CHOICES = [("", "— default —"), ("high", "High (wake / heads-up)"), ("normal", "Normal (battery-friendly)")]
FCM_SOUND_CHOICES = [("", "— default —"), ("default", "Play default sound"), ("silent", "Silent")]
FCM_NOTIF_PRIORITY_CHOICES = [("", "— default —"), ("min", "Min"), ("low", "Low"), ("default", "Default"), ("high", "High"), ("max", "Max")]
FCM_VISIBILITY_CHOICES = [("", "— default —"), ("private", "Private (hide on lock screen)"), ("public", "Public"), ("secret", "Secret")]

# Advanced-option keys whose form field "fcm_<key>" maps straight to the same key in the dict
# fcm.build_android_config expects. (ttl, raw and event_time are handled specially below.)
FCM_OPTION_KEYS = (
    "priority", "sound", "color", "notification_priority", "visibility", "collapse_tag",
    "sticky", "local_only", "notification_count", "ticker", "analytics_label",
    "restrict_package", "vibrate", "led_color", "led_on_ms", "led_off_ms",
)


PUSH_AUDIENCE_CHOICES = [
    ("everyone", "Everyone — every install, signed in or not"),
    ("signed_out", "Signed out — installs nobody is signed in on"),
    ("signed_in", "Signed in — every signed-in user"),
    ("account", "One account"),
]


# Where a push's link opens on the phone (the app reads "open_in": "normal", anything else = SyncUp tab).
PUSH_OPEN_IN_CHOICES = [
    ("normal", "Normal tab"),
    ("syncup", "SyncUp tab"),
]


class PushForm(forms.Form):
    audience = forms.ChoiceField(choices=PUSH_AUDIENCE_CHOICES, initial="everyone", label="Send to")
    account = forms.ModelChoiceField(
        queryset=AppAccount.objects.filter(is_active=True),
        required=False,
        empty_label="Choose an account…",
    )
    title = forms.CharField(max_length=200)
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))
    link_url = forms.CharField(
        required=False, max_length=500, label="Open URL on tap",
        help_text="Optional HTTPS URL (campaign/form) opened in the app on tap.",
    )
    # Normal tab: the address shows, like any website. SyncUp tab: the link's name shows instead of
    # its address, kept apart from normal browsing (signed-in phones; others open it in a Normal tab).
    open_in = forms.ChoiceField(choices=PUSH_OPEN_IN_CHOICES, required=False, initial="normal", label="Open the link in",
                                widget=forms.RadioSelect)
    link_title = forms.CharField(
        required=False, max_length=60, label="Name in the SyncUp tab",
        help_text="Shown instead of the address. Blank = the notification's title.",
    )
    image_url = forms.CharField(
        required=False, max_length=500, label="Image URL",
        help_text="Optional HTTPS image shown in the expanded notification (≈2:1, e.g. 1024×512).",
    )

    # ---- Advanced FCM options (apply to backgrounded / system-rendered pushes) ----
    fcm_priority = forms.ChoiceField(choices=FCM_PRIORITY_CHOICES, required=False, label="Delivery priority")
    fcm_sound = forms.ChoiceField(choices=FCM_SOUND_CHOICES, required=False, label="Sound")
    fcm_color = forms.CharField(required=False, max_length=7, label="Accent color", widget=forms.TextInput(attrs={"type": "color"}))
    fcm_notification_priority = forms.ChoiceField(choices=FCM_NOTIF_PRIORITY_CHOICES, required=False, label="Importance")
    fcm_visibility = forms.ChoiceField(choices=FCM_VISIBILITY_CHOICES, required=False, label="Lock-screen visibility")
    fcm_collapse_tag = forms.CharField(
        required=False, max_length=64, label="Collapse tag",
        help_text="A newer push with the same tag replaces the older one instead of stacking.",
    )
    fcm_ttl_hours = forms.IntegerField(
        required=False, min_value=0, max_value=672, label="TTL (hours)",
        help_text="How long FCM keeps trying if the device is offline (max 28 days). Blank = default.",
    )
    # ---- Group A extras ----
    fcm_sticky = forms.BooleanField(required=False, label="Ongoing / sticky (can't be swiped away)")
    fcm_local_only = forms.BooleanField(required=False, label="Local only (don't mirror to wearables)")
    fcm_restrict_package = forms.BooleanField(required=False, label="Deliver only to the SyncUp app")
    fcm_notification_count = forms.IntegerField(
        required=False, min_value=0, label="Badge count", help_text="Number on the app-icon badge.",
    )
    fcm_ticker = forms.CharField(required=False, max_length=200, label="Ticker text")
    fcm_analytics_label = forms.CharField(
        required=False, max_length=50, label="Analytics label",
        help_text="Groups this send in Firebase delivery reports.",
    )
    fcm_event_time = forms.DateTimeField(
        required=False, label="Event time",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"],
        help_text="Optional timestamp shown on the notification (interpreted as IST). Per-send only.",
    )
    fcm_vibrate = forms.CharField(
        required=False, max_length=100, label="Vibration pattern",
        help_text="Comma-separated seconds, e.g. 0.25, 0.25, 0.5 (channel-governed on Android 8+).",
    )
    fcm_led_color = forms.CharField(
        required=False, max_length=7, label="LED color", widget=forms.TextInput(attrs={"type": "color"}),
    )
    fcm_led_on_ms = forms.IntegerField(required=False, min_value=0, label="LED on (ms)")
    fcm_led_off_ms = forms.IntegerField(required=False, min_value=0, label="LED off (ms)")
    fcm_raw_json = forms.CharField(
        required=False, widget=forms.Textarea(attrs={"rows": 3}), label="Raw android overrides (JSON)",
        help_text='Any other FCM AndroidConfig field, merged last. e.g. {"notification":{"sticky":true}}',
    )
    fcm_save_defaults = forms.BooleanField(
        required=False, label="Save these as master defaults for future pushes",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self.fields)
        # In-place hints (skip color/select/checkbox/datetime widgets — they ignore placeholders).
        placeholders = {
            "title": "e.g. Weekend offer is live",
            "body": "The message users will read…",
            "link_url": "https://example.com/campaign",
            "image_url": "https://example.com/banner-1024x512.jpg",
            "fcm_collapse_tag": "e.g. promo-aug (newer replaces older)",
            "fcm_ttl_hours": "e.g. 24  (blank = default)",
            "fcm_notification_count": "e.g. 3",
            "fcm_ticker": "e.g. New offer available",
            "fcm_analytics_label": "e.g. aug-campaign",
            "fcm_vibrate": "e.g. 0.25, 0.25, 0.5",
            "fcm_led_on_ms": "e.g. 500",
            "fcm_led_off_ms": "e.g. 800",
            "fcm_raw_json": '{"notification": {"proxy": "ALLOW"}}',
        }
        for name, hint in placeholders.items():
            if name in self.fields:
                self.fields[name].widget.attrs.setdefault("placeholder", hint)
        # Pre-fill the advanced fields from the saved master defaults (unbound forms only).
        # event_time is per-send only, so it is never persisted or pre-filled.
        if not self.is_bound:
            defaults = AppConfig.load().fcm_push_defaults or {}
            for key in FCM_OPTION_KEYS:
                if defaults.get(key) not in (None, "", [], False):
                    self.fields[f"fcm_{key}"].initial = defaults[key]
            if defaults.get("ttl_seconds"):
                self.fields["fcm_ttl_hours"].initial = int(defaults["ttl_seconds"]) // 3600
            if defaults.get("raw"):
                self.fields["fcm_raw_json"].initial = json.dumps(defaults["raw"])

    def _clean_https(self, field):
        url = (self.cleaned_data.get(field) or "").strip()
        if url and not url.lower().startswith("https://"):
            raise forms.ValidationError("URL must be HTTPS (the in-app browser blocks non-secure URLs).")
        return url

    def clean_link_url(self):
        return self._clean_https("link_url")

    def clean_open_in(self):
        """Normal or SyncUp tab; when not chosen, what each audience always had (one account: SyncUp
        tab, everyone else: Normal). Signed-out installs can't open SyncUp tabs."""
        value = self.cleaned_data.get("open_in") or ""
        audience = self.data.get("audience")
        if audience == "signed_out":
            return "normal"
        if value not in ("normal", "syncup"):
            value = "syncup" if audience == "account" else "normal"
        return value

    def clean_image_url(self):
        return self._clean_https("image_url")

    def _clean_hex(self, field):
        color = (self.cleaned_data.get(field) or "").strip()
        if color and not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            raise forms.ValidationError("Enter a hex color like #RRGGBB.")
        return color

    def clean_fcm_color(self):
        return self._clean_hex("fcm_color")

    def clean_fcm_led_color(self):
        return self._clean_hex("fcm_led_color")

    def clean_fcm_raw_json(self):
        raw = (self.cleaned_data.get("fcm_raw_json") or "").strip()
        if not raw:
            return ""
        try:
            parsed = json.loads(raw)
        except ValueError as e:
            raise forms.ValidationError(f"Invalid JSON: {e}")
        if not isinstance(parsed, dict):
            raise forms.ValidationError("Raw overrides must be a JSON object, e.g. {\"collapse_key\":\"x\"}.")
        return raw

    def clean(self):
        data = super().clean()
        if data.get("audience") == "account" and not data.get("account"):
            self.add_error("account", "Choose the account to send to.")
        return data

    def fcm_options(self):
        """Collected advanced options as the dict fcm.build_android_config expects (post-clean).

        `persistable=False` on the returned nothing — callers persist this same dict as the master
        defaults; event_time is deliberately excluded from persistence (it's a one-off timestamp).
        """
        cd = self.cleaned_data
        opts = {}
        for key in FCM_OPTION_KEYS:
            val = cd.get(f"fcm_{key}")
            if val not in (None, "", [], False):
                opts[key] = val
        if cd.get("fcm_ttl_hours") not in (None, ""):
            opts["ttl_seconds"] = int(cd["fcm_ttl_hours"]) * 3600
        if cd.get("fcm_raw_json"):
            opts["raw"] = json.loads(cd["fcm_raw_json"])
        # event_time: per-send only. Interpret the naive picker value as server tz → RFC3339 UTC.
        et = cd.get("fcm_event_time")
        if et:
            if timezone.is_naive(et):
                et = timezone.make_aware(et, timezone.get_current_timezone())
            opts["event_time"] = et.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return opts


# "Repeat N times" interval, entered as a value + unit in the admin and stored as seconds.
# Minimum enforced below (MIN_INTERVAL_SECONDS) — Android throttles anything shorter when idle.
REMINDER_INTERVAL_UNITS = [
    ("60", "Minutes"),
    ("3600", "Hours"),
    ("86400", "Days"),
    ("604800", "Weeks"),
]

# Shortest interval we allow for a real reminder (15 minutes). Below this, Doze delays/bunches fires.
MIN_INTERVAL_SECONDS = 15 * 60


class ReminderForm(forms.ModelForm):
    # Not model fields — combined into repeat_interval_seconds on save.
    interval_value = forms.IntegerField(
        required=False, min_value=1, label="Repeat every",
    )
    interval_unit = forms.ChoiceField(
        required=False, choices=REMINDER_INTERVAL_UNITS, initial="60",
    )

    class Meta:
        model = AppReminder
        fields = ["account", "delivery", "title", "body", "custom_url",
                  "image_url", "scheduled_at", "recurrence",
                  "repeat_count", "is_active"]
        widgets = {
            "body": forms.Textarea(attrs={"rows": 3}),
            "scheduled_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M",
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].required = False
        self.fields["account"].empty_label = "All accounts (broadcast)"
        # datetime-local sends "YYYY-MM-DDTHH:MM"; accept a couple of extra shapes too.
        self.fields["scheduled_at"].input_formats = [
            "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
        ]
        # Show the stored (UTC) time as local (IST) in the picker.
        if self.instance and self.instance.pk and self.instance.scheduled_at:
            self.initial["scheduled_at"] = timezone.localtime(self.instance.scheduled_at)
        # "Repeat N times" fields only apply when recurrence == interval.
        self.fields["repeat_count"].label = "Number of times"
        self.fields["repeat_count"].required = False
        # When editing an interval reminder, show its seconds as the largest whole unit.
        secs = getattr(self.instance, "repeat_interval_seconds", 0) or 0
        if secs > 0:
            for mult, _ in reversed(REMINDER_INTERVAL_UNITS):  # weeks → seconds
                m = int(mult)
                if secs % m == 0:
                    self.initial.setdefault("interval_value", secs // m)
                    self.initial.setdefault("interval_unit", mult)
                    break
        _style(self.fields)

    def clean(self):
        cleaned = super().clean()
        seconds = 0
        is_cron = cleaned.get("delivery") == "cron"
        if cleaned.get("recurrence") == "interval":
            value = cleaned.get("interval_value")
            unit = cleaned.get("interval_unit")
            if not value or value < 1:
                self.add_error("interval_value", "Enter how often it repeats (1 or more).")
            if not unit:
                self.add_error("interval_unit", "Choose a unit.")
            if not cleaned.get("repeat_count") or cleaned.get("repeat_count") < 1:
                self.add_error("repeat_count", "Enter how many times it should fire (1 or more).")
            if value and unit:
                seconds = int(value) * int(unit)
                # A server-sent push can never repeat faster than the cron ticks (read live from
                # the admin-editable config); a device alarm can, but Doze bunches under ~15 min.
                cron_minutes = AppConfig.load().cron_dispatch_interval_minutes
                floor = cron_minutes * 60 if is_cron else MIN_INTERVAL_SECONDS
                if seconds < floor:
                    self.add_error(
                        "interval_value",
                        (
                            f"With server (cron) delivery the shortest repeat is "
                            f"{cron_minutes} minutes — the cron only runs that often."
                            if is_cron else
                            "Minimum repeat interval is 15 minutes "
                            "(shorter intervals aren't delivered reliably when the phone is idle)."
                        ),
                    )
        else:
            # Keep these clean for once/daily so they don't leak into the app payload.
            cleaned["repeat_count"] = 0
        self._interval_seconds = seconds
        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.repeat_interval_seconds = getattr(self, "_interval_seconds", 0)
        # Re-queue a server push whose time was moved (or that was just switched to cron
        # delivery) — otherwise an already-"sent" row sits there and never goes out again.
        if obj.delivery == "cron" and (
            "scheduled_at" in self.changed_data or "delivery" in self.changed_data
        ):
            obj.status = "pending"
            obj.claimed_at = None
            obj.last_error = None
        if commit:
            obj.save()
        return obj

    def clean_scheduled_at(self):
        dt = self.cleaned_data.get("scheduled_at")
        # The picker is naive; interpret it in the server timezone (IST) before saving.
        if dt and timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt

    def clean_custom_url(self):
        url = (self.cleaned_data.get("custom_url") or "").strip()
        if url and not url.lower().startswith("https://"):
            raise forms.ValidationError("Custom URL must be HTTPS (the in-app browser blocks non-secure URLs).")
        return url


class HomeShortcutForm(forms.ModelForm):
    """One home-page shortcut: title, address, category, on/off. Order is set by dragging on the list."""

    class Meta:
        model = HomeShortcut
        fields = ["title", "url", "category", "is_active", "give_token"]
        labels = {"url": "Address"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self.fields)
        self.fields["category"].queryset = ShortcutCategory.objects.all()
        self.fields["category"].empty_label = None

    def clean_url(self):
        from .home_shortcuts import normalize_url
        url = normalize_url(self.cleaned_data.get("url"))
        if not url:
            raise forms.ValidationError("Enter a web address, like https://www.example.com")
        return url
