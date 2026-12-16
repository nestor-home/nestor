# Notifications on the person's devices, from the account menu (features/notifications).
notifications-open = Notifications
notifications-title = Notifications
notifications-description = Messages written to you on your thread ring on the devices you turn on here, even when the admin is closed.
notifications-turn-on = Turn on for this device
notifications-turn-off = Turn off on this device
notifications-on-here = On for this device
notifications-refused = Notifications were refused. Allow them in this browser's settings for this site, then try again.
notifications-devices = Your devices
notifications-none = No device takes your notifications yet.
notifications-this-device = This device
notifications-device-unnamed = Unnamed device
notifications-added = Added
notifications-last = last notification
notifications-remove = Turn off
notifications-remove-label = Turn off notifications on { $device }
notifications-blocked = { $why ->
    [insecure] Notifications need the admin on an https address. Open it at its public https address (the admin's public_url), then come back here.
    [home-screen] On an iPhone or an iPad, notifications only reach the admin added to the home screen: Share, then Add to Home Screen, and open it from there (iOS 16.4 or later).
    [denied] This browser refuses notifications from this site. Allow them in its settings for this address, then come back here.
   *[unsupported] This browser cannot take notifications. On an iPhone or an iPad, iOS 16.4 or later is needed.
}
notifications-unavailable = { $why ->
    [no_web] This instance has no web thread: add the web channel to its configuration to receive notifications.
   *[no_secret_key] Notifications need the instance key (NESTOR_SECRET_KEY), which signs them. Set it, then restart.
}
