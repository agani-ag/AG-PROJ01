"""
URL configuration for main project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

from mobileapi import pesu as mobile_pesu
from mobileapi import share_web
from mobileapi import talk_web
from mobileapi import tv_apk
from mobileapi import views as mobile_views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('app/v1/', include('mobileapi.urls')),          # mobile JSON API
    path('mobile/', include('mobileapi.admin_urls')),    # mobile HTML admin (superuser)
    path('cron/', include('mobileapi.cron_urls')),       # external cron service (shared-secret)
    path('partner/v1/', include('mobileapi.partner_urls')),  # partner provisioning API (API key)
    path('', include('mobileapi.channel_urls')),         # the Channels list's private link (see channel_lists.py)
    path('', include('mobileapi.radio_urls')),           # AudioSync presence (open; see radio.py)
    path('chat/', include('mobileapi.chat_urls')),       # user↔admin web chat (opened in the app WebView)
    # Public privacy policy page — use this URL in Play Console → App content.
    path('privacy/', mobile_views.privacy_policy, name='privacy_policy'),
    # Pesu's rules, and the child-safety (CSAE) standards Play asks for — public pages.
    path('pesu/terms/', mobile_pesu.terms, name='pesu_terms'),
    path('child-safety/', mobile_pesu.child_safety, name='child_safety'),
    # Talk on the web (talk_web.py): the page, and its linking calls (the Talk API itself is under app/v1/pesu/).
    path('talk', talk_web.page, name='talk_web'),
    path('talk/', talk_web.page),
    path('talk/api/pair', talk_web.pair, name='talk_web_pair'),
    path('talk/api/state', talk_web.state, name='talk_web_state'),
    path('talk/api/logout', talk_web.logout, name='talk_web_logout'),
    # SyncUp Share on the web (share_web.py): files straight between a browser and a phone; /share/<code>/ joins one.
    path('share', share_web.page, name='share_web'),
    path('share/', share_web.page),
    path('share/save-worker.js', share_web.save_worker, name='share_web_save_worker'),
    path('share/api/ticket', share_web.ticket, name='share_web_ticket'),
    path('share/api/drop/<str:code>', share_web.drop, name='share_web_drop'),
    path('share/<str:code>/', share_web.page, name='share_web_code'),
    # SyncUp for TVs without the Play Store (tv_apk.py): the page, the file, and its version.
    path('tv', tv_apk.install_page, name='tv_install'),
    path('tv/', tv_apk.install_page),
    path('tv/SyncUp.apk', tv_apk.download, name='tv_download'),
    path('tv/latest.json', tv_apk.latest, name='tv_latest'),
    # QR codes / shared links (app qr/Qr.kt): a page any camera opens, with "Open in SyncUp".
    path('go/<str:kind>/<str:code>/', mobile_views.go_page, name='go_page'),
    # Android App Links: proves the SyncUp app may open those /go/ links itself (scanned with the phone's camera).
    path('.well-known/assetlinks.json', mobile_views.assetlinks, name='assetlinks'),
    path('', include('syncup.urls')),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
