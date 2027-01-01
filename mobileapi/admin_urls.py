"""HTML admin routes for the SyncUp mobile API — mounted at /mobile/ (superuser-only)."""
from django.urls import path

from . import admin_insights as insights
from . import admin_dns as dns
from . import admin_shortcuts as sc
from . import admin_views as v
from . import cloud_api, cloud_replace
from . import own_songs
from . import push_ai
from . import pesu_admin
from . import live
from . import channels_admin as channels
from . import support_calls
from . import tv_apk

urlpatterns = [
    path("", v.dashboard, name="mobile_dashboard"),

    # Accounts
    path("accounts", v.accounts, name="mobile_accounts"),
    path("accounts/add", v.account_add, name="mobile_account_add"),
    path("accounts/<int:account_id>", v.account_edit, name="mobile_account_edit"),
    # The account page's Cloud files card: the browser uploads / deletes at Cloudinary itself, the server signs.
    path("accounts/<int:account_id>/cloud/sign", cloud_api.console_sign, name="mobile_account_cloud_sign"),
    path("accounts/<int:account_id>/cloud/uploaded", cloud_api.console_uploaded, name="mobile_account_cloud_uploaded"),
    path("accounts/<int:account_id>/cloud/deleted", cloud_api.console_deleted, name="mobile_account_cloud_deleted"),
    path("cloud/files.json", cloud_api.console_files, name="mobile_cloud_files_json"),
    path("cloud/replace", cloud_replace.console_replace_sign, name="mobile_cloud_replace"),
    path("cloud/images.json", cloud_api.console_image_search, name="mobile_cloud_image_search"),
    # Cloud gallery → Own Songs: list, sign (upload / delete), add, deleted.
    path("songs.json", own_songs.console_list, name="mobile_songs_json"),
    path("songs/sign", own_songs.console_sign, name="mobile_songs_sign"),
    path("songs/add", own_songs.console_add, name="mobile_songs_add"),
    path("songs/deleted", own_songs.console_deleted, name="mobile_songs_deleted"),
    path("songs/move", own_songs.console_move, name="mobile_songs_move"),
    path("songs/replace", own_songs.console_replace, name="mobile_songs_replace"),
    path("accounts/<int:account_id>/delete", v.account_delete, name="mobile_account_delete"),
    path("accounts/<int:account_id>/signout", v.account_signout, name="mobile_account_signout"),
    path("accounts/<int:account_id>/reset", v.account_reset, name="mobile_account_reset"),

    # Links
    path("links/add", v.link_add, name="mobile_link_add"),
    path("links/<int:link_id>/edit", v.link_edit, name="mobile_link_edit"),
    path("links/<int:link_id>/delete", v.link_delete, name="mobile_link_delete"),

    # General links (shown to all users)
    path("general-links", v.general_links, name="mobile_general_links"),
    path("general-links/add", v.general_link_add, name="mobile_general_link_add"),
    path("general-links/<int:link_id>/edit", v.general_link_edit, name="mobile_general_link_edit"),
    path("site-tokens/reset", v.site_tokens_reset, name="mobile_site_tokens_reset"),

    # Verification test tool (send OTP / code / number prompts to a user)
    # DNS services: what phones can choose from for browsing in SyncUp
    path("dns", dns.page, name="mobile_dns"),
    path("dns/save", dns.save, name="mobile_dns_save"),
    path("dns/test", dns.test, name="mobile_dns_test"),
    path("dns/<int:service_id>/toggle", dns.toggle, name="mobile_dns_toggle"),
    path("dns/<int:service_id>/move", dns.move, name="mobile_dns_move"),
    path("dns/<int:service_id>/delete", dns.delete, name="mobile_dns_delete"),
    # Home shortcuts: the app's home page catalogue (for everyone)
    path("home-shortcuts", sc.home_shortcuts, name="mobile_home_shortcuts"),
    path("home-shortcuts/add", sc.shortcut_add, name="mobile_home_shortcut_add"),
    path("home-shortcuts/<int:shortcut_id>/edit", sc.shortcut_edit, name="mobile_home_shortcut_edit"),
    path("home-shortcuts/<int:shortcut_id>/toggle", sc.shortcut_toggle, name="mobile_home_shortcut_toggle"),
    path("home-shortcuts/<int:shortcut_id>/delete", sc.shortcut_delete, name="mobile_home_shortcut_delete"),
    path("home-shortcuts/categories/add", sc.category_add, name="mobile_shortcut_category_add"),
    path("home-shortcuts/categories/<int:category_id>/rename", sc.category_rename, name="mobile_shortcut_category_rename"),
    path("home-shortcuts/categories/<int:category_id>/toggle", sc.category_toggle, name="mobile_shortcut_category_toggle"),
    path("home-shortcuts/categories/<int:category_id>/delete", sc.category_delete, name="mobile_shortcut_category_delete"),
    path("home-shortcuts/reorder", sc.reorder, name="mobile_home_shortcuts_reorder"),
    path("home-shortcuts/bulk", sc.bulk_add, name="mobile_home_shortcuts_bulk"),

    path("verify-test", v.action_test, name="mobile_action_test"),

    # Partners (B2B provisioning API)
    path("partners", v.partners, name="mobile_partners"),
    path("partners/<int:partner_id>/regenerate", v.partner_regenerate, name="mobile_partner_regenerate"),
    path("partners/<int:partner_id>/toggle", v.partner_toggle, name="mobile_partner_toggle"),

    # Telegram (our bot config, onboarding kit, send test, logs)
    path("telegram", v.telegram_page, name="mobile_telegram"),
    path("telegram/save", v.telegram_save, name="mobile_telegram_save"),
    path("telegram/verify", v.telegram_verify, name="mobile_telegram_verify"),
    path("telegram/discover", v.telegram_discover, name="mobile_telegram_discover"),
    path("telegram/test", v.telegram_test, name="mobile_telegram_test"),
    path("telegram/backup", v.telegram_backup_save, name="mobile_telegram_backup_save"),
    path("telegram/backup/now", v.telegram_backup_now, name="mobile_telegram_backup_now"),
    # Which Telegram chats each partner may send to
    path("telegram/partner/<int:partner_id>/chats/add", v.telegram_partner_chat_add, name="mobile_telegram_chat_add"),
    path("telegram/chats/<int:chat_pk>/delete", v.telegram_partner_chat_delete, name="mobile_telegram_chat_delete"),
    path("telegram/partner/<int:partner_id>/allow-any", v.telegram_partner_allow_any, name="mobile_telegram_allow_any"),
    # The registry of chats our bot is in
    path("telegram/chats/refresh", v.telegram_chats_refresh, name="mobile_telegram_chats_refresh"),
    path("telegram/chats/recheck", v.telegram_chats_recheck, name="mobile_telegram_chats_recheck"),
    path("telegram/chats/<int:chat_pk>/refresh", v.telegram_chat_refresh_one, name="mobile_telegram_chat_refresh"),
    path("telegram/chats/<int:chat_pk>/assign", v.telegram_chat_assign, name="mobile_telegram_chat_assign"),
    path("telegram/chats/<int:chat_pk>/forget", v.telegram_chat_forget, name="mobile_telegram_chat_forget"),

    # Radio (live channel registry + AudioSync ingest key)
    path("tv-app", tv_apk.page, name="mobile_tv_apk"),
    path("tv-app/upload", tv_apk.upload, name="mobile_tv_apk_upload"),
    path("tv-app/<int:apk_id>/delete", tv_apk.delete, name="mobile_tv_apk_delete"),
    path("channels", channels.page, name="mobile_channels"),
    path("channels/rows", channels.rows, name="mobile_channels_rows"),
    path("channels/mark", channels.mark, name="mobile_channels_mark"),
    path("channels/read", channels.read, name="mobile_channels_read"),
    path("channels/delete-link", channels.delete_link, name="mobile_channels_delete_link"),
    path("channels/new-link", channels.new_link, name="mobile_channels_new_link"),
    path("channels/accounts", channels.accounts, name="mobile_channels_accounts"),
    path("channels/send", channels.send, name="mobile_channels_send"),

    path("radio", v.radio_page, name="mobile_radio"),
    path("radio/save", v.radio_save, name="mobile_radio_save"),
    path("radio/channels/<int:channel_id>/remove", v.radio_channel_remove, name="mobile_radio_channel_remove"),
    path("radio/rows", v.radio_rows, name="mobile_radio_rows"),

    # Devices
    path("devices", v.devices, name="mobile_devices"),
    path("devices/<int:device_pk>", insights.device_detail, name="mobile_device_detail"),
    path("devices/<int:device_id>/deactivate", v.device_deactivate, name="mobile_device_deactivate"),

    # Config + Push + Remote Config
    path("config", v.config, name="mobile_config"),
    path("remote-config", v.remote_config, name="mobile_remote_config"),
    path("push", v.push, name="mobile_push"),
    path("push/ai", push_ai.suggest, name="mobile_push_ai"),
    path("push-log", v.push_log, name="mobile_push_log"),

    # Reminders (device-fired)
    path("reminders", v.reminders, name="mobile_reminders"),
    path("reminders/<int:reminder_id>/edit", v.reminder_edit, name="mobile_reminder_edit"),
    path("reminders/<int:reminder_id>/delete", v.reminder_delete, name="mobile_reminder_delete"),
    path("reminders/<int:reminder_id>/toggle", v.reminder_toggle, name="mobile_reminder_toggle"),
    path("reminders/<int:reminder_id>/receipts", v.reminder_receipts, name="mobile_reminder_receipts"),

    # Chats (user ↔ admin)
    path("chats", v.chats, name="mobile_chats"),
    path("chats/list.json", v.chat_list_json, name="mobile_chat_list_json"),
    path("chats/people.json", v.chat_people_json, name="mobile_chat_people_json"),
    path("chats/<int:account_id>/messages.json", v.chat_thread_json, name="mobile_chat_thread_json"),
    path("chats/<int:account_id>/reply", v.chat_reply_json, name="mobile_chat_reply_json"),
    path("chats/counts.json", v.chat_counts_json, name="mobile_chat_counts"),
    path("chats/<int:account_id>/typing", v.chat_typing_admin, name="mobile_chat_typing"),
    path("chats/<int:account_id>/clear", v.chat_clear_json, name="mobile_chat_clear"),
    path("chats/<int:account_id>/image", v.chat_image_sign, name="mobile_chat_image"),
    path("chats/<int:account_id>", v.chat_detail, name="mobile_chat_detail"),
    # Calls with people (support_calls.py): the portal's side; the paths match the app's under /app/v1/.
    path("call", support_calls.portal_window, name="mobile_call"),
    path("chat/inbox/<int:account_id>/call", support_calls.portal_start, name="mobile_call_start"),
    path("chat/calls/now", support_calls.portal_now, name="mobile_call_now"),
    path("chat/calls/<str:token>", support_calls.portal_one, name="mobile_call_one"),
    path("chat/calls/<str:token>/<str:action>", support_calls.portal_act, name="mobile_call_act"),

    # Pesu (anonymous chat): the switch, counts and reports — only reported chats can be read
    path("live/ticket", live.console_ticket, name="mobile_live_ticket"),  # the portal joins the live relay
    path("live", live.live_page, name="mobile_live"),
    path("live/labels", live.labels, name="mobile_live_labels"),
    path("live/banner", live.banner, name="mobile_live_banner"),
    path("pesu", pesu_admin.home, name="mobile_pesu"),
    path("pesu/save", pesu_admin.save, name="mobile_pesu_save"),
    path("pesu/reports/<int:report_id>", pesu_admin.report_detail, name="mobile_pesu_report"),
    path("pesu/reports/<int:report_id>/action", pesu_admin.report_action, name="mobile_pesu_report_action"),
]
