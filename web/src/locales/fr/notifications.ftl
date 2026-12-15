# Notifications sur les appareils de la personne, depuis le menu du compte (features/notifications).
notifications-open = Notifications
notifications-title = Notifications
notifications-description = Les messages qui vous sont écrits dans votre fil sonnent sur les appareils activés ici, même admin fermée.
notifications-turn-on = Activer sur cet appareil
notifications-turn-off = Désactiver sur cet appareil
notifications-on-here = Activées sur cet appareil
notifications-refused = Les notifications ont été refusées. Autorisez-les pour ce site dans les réglages du navigateur, puis réessayez.
notifications-devices = Vos appareils
notifications-none = Aucun appareil ne reçoit encore vos notifications.
notifications-this-device = Cet appareil
notifications-device-unnamed = Appareil sans nom
notifications-added = Ajouté
notifications-last = dernière notification
notifications-remove = Désactiver
notifications-remove-label = Désactiver les notifications sur { $device }
notifications-blocked = { $why ->
    [insecure] Les notifications demandent l'admin sur une adresse https. Ouvrez-la à son adresse publique en https (la public_url de l'admin), puis revenez ici.
    [home-screen] Sur iPhone ou iPad, les notifications n'arrivent qu'à l'admin ajoutée à l'écran d'accueil : Partager, puis Sur l'écran d'accueil, et ouvrez-la depuis là (iOS 16.4 ou plus récent).
    [denied] Ce navigateur refuse les notifications de ce site. Autorisez-les dans ses réglages pour cette adresse, puis revenez ici.
   *[unsupported] Ce navigateur ne peut pas recevoir de notifications. Sur iPhone ou iPad, il faut iOS 16.4 ou plus récent.
}
notifications-unavailable = { $why ->
    [no_web] Cette instance n'a pas de fil sur le web : ajoutez le canal web à sa configuration pour recevoir des notifications.
   *[no_secret_key] Les notifications demandent la clé de l'instance (NESTOR_SECRET_KEY), qui les signe. Renseignez-la, puis redémarrez.
}
