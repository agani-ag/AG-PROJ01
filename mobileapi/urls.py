"""Routes for the SyncUp mobile API — mounted under /app/v1/ (see main/urls.py)."""
from django.urls import path

from . import views
from . import chat_api
from . import pesu
from . import people
from . import talk_groups
from . import talk_more
from . import talk_lock
from . import support_calls
from . import talk_calls
from . import live
from . import drops
from . import radio
from . import account_views
from . import browser_sync
from . import dns_services
from . import home_shortcuts
from . import notifications_api
from . import cloud_api
from . import cloud_notify
from . import own_songs

urlpatterns = [
    path("auth/login", views.login, name="app_login"),
    path("auth/logout", views.logout, name="app_logout"),
    path("auth/signup", account_views.signup, name="app_signup"),
    path("account/profile", account_views.profile_update, name="app_profile_update"),
    path("account/about", account_views.about_update, name="app_about_update"),  # date of birth, gender
    path("account/username-check", account_views.username_check, name="app_username_check"),
    path("account/partners", account_views.partners, name="app_partners"),
    path("account/partners/<int:connection_id>/enable", account_views.partner_enable, name="app_partner_enable"),
    path("account/partners/<int:connection_id>/disable", account_views.partner_disable, name="app_partner_disable"),
    path("device/hello", account_views.device_hello, name="app_device_hello"),
    path("device/beat", account_views.device_beat, name="app_device_beat"),
    path("browser/sync", browser_sync.browser_sync, name="app_browser_sync"),
    path("browser/sync/delete", browser_sync.browser_sync_delete, name="app_browser_sync_delete"),
    path("radio/channels", radio.channels, name="app_radio_channels"),
    # Own Songs (Music → Online), for everyone: the list, each song's link (on to Cloudinary) and the phones' play reports.
    path("songs", own_songs.songs, name="app_songs"),
    path("songs/played", own_songs.played, name="app_songs_played"),
    path("songs/<int:song_id>/play", own_songs.play, name="app_song_play"),
    path("account/urls", views.account_urls, name="app_account_urls"),
    path("account/me", views.account_me, name="app_account_me"),
    path("sync", views.sync, name="app_sync"),
    # Notifications page (New / Read) — signed in, or signed out by device id + secret.
    path("notifications", notifications_api.notifications, name="app_notifications"),
    path("notifications/read", notifications_api.notifications_read, name="app_notifications_read"),
    path("notifications/count", notifications_api.notifications_count, name="app_notifications_count"),
    path("account/links", views.account_link_add, name="app_account_link_add"),
    path("account/links/<int:link_id>/delete", views.account_link_delete, name="app_account_link_delete"),
    path("partner/notify", views.partner_notify, name="app_partner_notify"),
    path("account/change-password", views.change_password, name="app_change_password"),
    path("account/delete", views.delete_account, name="app_account_delete"),
    path("devices/register", views.device_register, name="app_device_register"),
    path("devices/unregister", views.device_unregister, name="app_device_unregister"),
    path("reminders", views.reminders, name="app_reminders"),
    path("reminders/ack", views.reminder_ack, name="app_reminder_ack"),
    path("chat/session", views.chat_session, name="app_chat_session"),
    path("chat/unread", views.chat_unread, name="app_chat_unread"),
    # Native Chat with admin (chat_api.py): the person's thread, and the support agents' inbox.
    path("chat/thread", chat_api.thread, name="app_chat_thread"),
    path("chat/send", chat_api.send, name="app_chat_send"),
    path("chat/typing", chat_api.typing, name="app_chat_typing"),
    path("chat/image", chat_api.image, name="app_chat_image"),
    path("chat/messages/<int:message_id>/<str:action>", chat_api.message_change, name="app_chat_message_change"),
    path("chat/inbox", chat_api.inbox, name="app_chat_inbox"),
    path("chat/inbox/people", chat_api.inbox_people, name="app_chat_inbox_people"),
    path("chat/inbox/<int:account_id>", chat_api.inbox_thread, name="app_chat_inbox_thread"),
    path("chat/inbox/<int:account_id>/reply", chat_api.inbox_reply, name="app_chat_inbox_reply"),
    path("chat/inbox/<int:account_id>/typing", chat_api.inbox_typing, name="app_chat_inbox_typing"),
    path("chat/inbox/<int:account_id>/clear", chat_api.inbox_clear, name="app_chat_inbox_clear"),
    path("chat/inbox/<int:account_id>/image", chat_api.inbox_image, name="app_chat_inbox_image"),
    path("chat/inbox/<int:account_id>/messages/<int:message_id>/<str:action>", chat_api.inbox_message_change,
         name="app_chat_inbox_message_change"),
    # Calls with support (support_calls.py): the person's side and the agents' side.
    path("chat/call", support_calls.start, name="app_chat_call"),
    path("chat/inbox/<int:account_id>/call", support_calls.agent_start, name="app_chat_inbox_call"),
    path("chat/calls/now", support_calls.now, name="app_chat_call_now"),
    path("chat/calls/<str:token>", support_calls.one, name="app_chat_call_one"),
    path("chat/calls/<str:token>/<str:action>", support_calls.act, name="app_chat_call_act"),
    # Pesu — anonymous chat (pesu.py): a phone key signed out, the sign-in token signed in.
    path("pesu/me", pesu.me, name="app_pesu_me"),
    path("pesu/start", pesu.start, name="app_pesu_start"),
    path("pesu/me/delete", pesu.delete_me, name="app_pesu_delete"),
    path("pesu/media", pesu.media, name="app_pesu_media"),
    path("pesu/chats", pesu.chats, name="app_pesu_chats"),
    path("pesu/chats/start", pesu.start_chat, name="app_pesu_start_chat"),
    path("pesu/find", pesu.find, name="app_pesu_find"),
    path("pesu/forward", talk_more.forward, name="app_pesu_forward"),
    path("pesu/search", talk_more.search, name="app_pesu_search"),
    path("pesu/chats/<int:chat_id>/search", talk_more.chat_search, name="app_pesu_chat_search"),
    path("pesu/groups/<int:group_id>/search", talk_more.group_search, name="app_pesu_group_search"),
    path("pesu/chats/<int:chat_id>", pesu.chat_thread, name="app_pesu_thread"),
    path("pesu/chats/<int:chat_id>/send", pesu.send, name="app_pesu_send"),
    path("pesu/chats/<int:chat_id>/messages/<int:message_id>/<str:action>", pesu.message_change,
         name="app_pesu_message_change"),
    path("pesu/chats/<int:chat_id>/accept", pesu.accept, name="app_pesu_accept"),
    path("pesu/chats/<int:chat_id>/decline", pesu.decline, name="app_pesu_decline"),
    path("pesu/chats/<int:chat_id>/hide", pesu.hide, name="app_pesu_hide"),
    path("pesu/chats/<int:chat_id>/clear", pesu.clear, name="app_pesu_clear"),
    path("pesu/chats/<int:chat_id>/lock", talk_lock.lock_chat, name="app_pesu_lock_chat"),
    path("pesu/lock/pin", talk_lock.set_pin, name="app_pesu_lock_pin"),
    path("pesu/lock/check", talk_lock.check, name="app_pesu_lock_check"),
    path("pesu/lock/reset", talk_lock.reset, name="app_pesu_lock_reset"),
    path("pesu/chats/<int:chat_id>/report", pesu.report, name="app_pesu_report"),
    path("pesu/block", pesu.block, name="app_pesu_block"),
    path("pesu/unblock", pesu.unblock, name="app_pesu_unblock"),
    path("pesu/blocked", pesu.blocked, name="app_pesu_blocked"),
    # Battery sharing (talk_battery.py): this phone's level now.
    path("pesu/battery", pesu.battery, name="app_pesu_battery"),
    # Talk on the web (talk_web.py): Talk → Linked devices on the phone.
    path("pesu/web/find", pesu.web_find, name="app_pesu_web_find"),
    path("pesu/web/links", pesu.web_links, name="app_pesu_web_links"),
    path("pesu/web/logout", pesu.web_logout, name="app_pesu_web_logout_all"),
    path("pesu/web/settings", pesu.web_settings, name="app_pesu_web_settings"),
    path("pesu/web/<int:link_id>/answer", pesu.web_answer, name="app_pesu_web_answer"),
    path("pesu/web/<int:link_id>/logout", pesu.web_logout, name="app_pesu_web_logout"),
    # Talk calls (talk_calls.py): voice and video between two people.
    path("pesu/chats/<int:chat_id>/call", talk_calls.start, name="app_pesu_call"),
    path("pesu/calls/now", talk_calls.now, name="app_pesu_call_now"),
    path("pesu/calls/<str:token>", talk_calls.one, name="app_pesu_call_one"),
    path("pesu/calls/<str:token>/<str:action>", talk_calls.act, name="app_pesu_call_act"),
    path("live/ticket", live.ticket, name="app_live_ticket"),  # SyncUp Live relay (live.py)
    # Talk → Groups: each People group's chat (talk_groups.py).
    path("pesu/groups", talk_groups.groups, name="app_pesu_groups"),
    path("pesu/groups/<int:group_id>", talk_groups.thread, name="app_pesu_group_thread"),
    path("pesu/groups/<int:group_id>/send", talk_groups.send, name="app_pesu_group_send"),
    path("pesu/groups/<int:group_id>/messages/<int:message_id>/<str:action>", talk_groups.message_change,
         name="app_pesu_group_message_change"),
    path("pesu/groups/<int:group_id>/mute", talk_groups.mute, name="app_pesu_group_mute"),
    path("pesu/groups/<int:group_id>/report", talk_groups.report, name="app_pesu_group_report"),
    # People (people.py): connections, groups, sharing, assigning, ledgers — Settings → People in the app.
    path("people/state", people.state, name="app_people_state"),
    path("people/code/<str:code>", people.code_lookup, name="app_people_code"),
    path("people/connect", people.connect, name="app_people_connect"),
    path("people/connections/<int:conn_id>/answer", people.connection_answer, name="app_people_conn_answer"),
    path("people/connections/<int:conn_id>/label", people.connection_label, name="app_people_conn_label"),
    path("people/connections/<int:conn_id>/remove", people.connection_remove, name="app_people_conn_remove"),
    path("people/groups/new", people.group_new, name="app_people_group_new"),
    path("people/groups/join", people.group_join, name="app_people_group_join"),
    path("people/groups/<int:group_id>/edit", people.group_edit, name="app_people_group_edit"),
    path("people/groups/<int:group_id>/delete", people.group_delete, name="app_people_group_delete"),
    path("people/groups/<int:group_id>/leave", people.group_leave, name="app_people_group_leave"),
    path("people/groups/<int:group_id>/invite", people.group_invite, name="app_people_group_invite"),
    path("people/groups/<int:group_id>/uninvite", people.group_uninvite, name="app_people_group_uninvite"),
    path("people/groups/<int:group_id>/remove", people.group_remove, name="app_people_group_remove"),
    path("people/groups/<int:group_id>/owner", people.group_owner, name="app_people_group_owner"),
    path("people/invites/<int:invite_id>/answer", people.invite_answer, name="app_people_invite_answer"),
    path("people/ask", people.ask, name="app_people_ask"),
    path("people/asks/<int:ask_id>/answer", people.ask_answer, name="app_people_ask_answer"),
    path("people/share", people.share, name="app_people_share"),
    path("people/spaces/<int:space_id>/leave", people.space_leave, name="app_people_space_leave"),
    path("people/settings", people.settings_save, name="app_people_settings"),
    path("people/assign", people.assign, name="app_people_assign"),
    path("people/assignments/<int:assign_id>/edit", people.assignment_edit, name="app_people_assign_edit"),
    path("people/assignments/<int:assign_id>/cancel", people.assignment_cancel, name="app_people_assign_cancel"),
    path("people/assignments/<int:assign_id>/answer", people.assignment_answer, name="app_people_assign_answer"),
    path("people/ledger", people.ledger, name="app_people_ledger"),
    path("people/ledger/add", people.ledger_add, name="app_people_ledger_add"),
    path("people/ledger/<int:entry_id>/delete", people.ledger_delete, name="app_people_ledger_delete"),
    path("people/before-delete", people.before_delete, name="app_people_before_delete"),
    # Share across the internet (drops.py): a file by code, or to my other device
    path("drops/sign", drops.sign, name="app_drop_sign"),
    path("drops", drops.create, name="app_drop_create"),
    path("drops/<str:code>", drops.fetch, name="app_drop_fetch"),
    path("config", views.config, name="app_config"),
    path("shortcuts", home_shortcuts.catalog, name="app_shortcuts"),  # home page catalogue, no sign-in
    path("dns", dns_services.catalog, name="app_dns"),  # DNS services for browsing, no sign-in
    path("general-links", views.general_links, name="app_general_links"),  # SyncUp links for everyone, no sign-in
    # Partner action / verification prompts shown on the phone
    # App → Tools → Cloudinary (cloud_api.py): the server signs, the phone talks to Cloudinary itself.
    path("cloud/access", cloud_api.access, name="app_cloud_access"),
    path("cloud/credentials", cloud_api.credentials, name="app_cloud_credentials"),
    path("cloud/files", cloud_api.files, name="app_cloud_files"),
    path("cloud/look", cloud_api.look, name="app_cloud_look"),
    path("cloud/sign", cloud_api.sign_request, name="app_cloud_sign"),
    path("cloud/uploaded", cloud_api.uploaded, name="app_cloud_uploaded"),
    path("cloud/deleted", cloud_api.deleted, name="app_cloud_deleted"),
    path("cloud/renamed", cloud_api.renamed, name="app_cloud_renamed"),
    path("cloud/folders", cloud_api.folder_create, name="app_cloud_folder_create"),
    path("cloud/folders/delete", cloud_api.folder_delete, name="app_cloud_folder_delete"),
    path("cloud/accounts", cloud_api.accounts, name="app_cloud_accounts"),
    path("cloud/pending", cloud_api.pending, name="app_cloud_pending"),
    path("cloud/usage", cloud_api.usage, name="app_cloud_usage"),
    path("cloud/stats", cloud_api.stats, name="app_cloud_stats"),
    # Cloudinary calls this on every upload / move / rename / delete (Console → Settings → Webhook Notifications).
    path("cloud/notify", cloud_notify.notify, name="app_cloud_notify"),
    path("action/<int:action_id>", views.action_get, name="app_action_get"),
    path("action/<int:action_id>/respond", views.action_respond, name="app_action_respond"),
]
