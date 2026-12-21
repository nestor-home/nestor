# Erreurs de l'API d'administration (`error-<code>`) : montrées telles quelles.

error-unauthenticated = Connectez-vous pour continuer.
error-bad-token = Token d'admin manquant ou invalide.
error-forbidden = Votre compte n'a pas accès à cette fonction.
error-csrf-failed = Requête refusée : rechargez la page et recommencez.
error-unsupported-media-type = Le corps de la requête doit être du JSON.
error-not-found = Introuvable.
error-method-not-allowed = Méthode non permise.
error-http-error = Requête refusée.
error-invalid-request = Requête invalide ({ $fields }).
error-invalid = Action impossible : { $detail }.
error-provider-error = Le service ne répond pas : { $detail }.
error-invalid-credentials = Identifiant ou mot de passe incorrect.
error-throttled = Trop d'essais. Réessayez dans { $minutes ->
    [one] une minute
   *[other] { $minutes } minutes
}.
error-weak-password = Choisissez un mot de passe d'au moins { $length } caractères.
error-invalid-login = L'identifiant est un e-mail ou un nom d'utilisateur (lettres, chiffres, . _ + @ -).
error-wrong-password = Le mot de passe actuel est incorrect.
error-use-me-password = Changez votre mot de passe depuis votre profil.
error-unknown-locale = Cette langue n'est pas disponible.
error-last-owner = Le foyer doit garder au moins un propriétaire : nommez-en un autre d'abord.
error-conflict = Cet identifiant est déjà pris, ou cette personne a déjà un compte.
error-unknown-person = Choisissez une personne du foyer.
error-person-required = Un compte membre ou invité doit être lié à une personne du foyer.
error-invitation-unknown = Invitation introuvable.
error-invitation-used = Cette invitation a déjà servi.
error-invitation-expired = Cette invitation a expiré : demandez-en une nouvelle.
error-invitation-revoked = Cette invitation a été retirée.
error-no-connectors = Aucun connecteur n'est installé sur cette instance.
error-connector-unknown = Aucun connecteur « { $kind } » n'est installé.
error-connection-unknown = Cette connexion n'existe pas ou a été supprimée.
error-not-oauth = { $connector } ne se connecte pas par OAuth.
error-oauth = { $connector } se connecte par OAuth.
error-client-incomplete = Renseignez l'ID client et le secret OAuth.
error-client-missing = Enregistrez d'abord le client OAuth de ce service.
error-client-required = Ce serveur n'enregistre aucun client pour Nestor : créez un client OAuth sur le service, puis renseignez son identifiant et son secret.
error-own-connections-only = Vous ne pouvez connecter un compte que pour vous-même.
error-fields-missing = Champs manquants : { $fields }.
error-provider-refused = Le service a refusé la connexion : { $detail }.
error-push-device-unknown = Cet appareil ne reçoit pas vos notifications.
error-push-subscription-invalid = L'abonnement de ce navigateur ne peut pas recevoir de notifications : il faut une adresse https.
error-push-unavailable = Les notifications sont désactivées sur cette instance.
error-service-refused = { $reason }
error-unknown-tool = Outils inconnus : { $tools }.
error-invalid-code = Le code fait 6 chiffres, affichés ou dits par l'appareil.
error-pairing-refused = Aucun appareil n'attend ce code : il est faux, a expiré, ou l'appareil est déjà appairé.
error-not-a-device-code-method = Cette méthode ne passe pas par un code saisi ici.
error-addition-unknown = Ajout introuvable.
error-addition-over = Cet ajout est terminé : appareil appairé, ajout annulé ou expiré.
error-too-many-additions = Trop d'ajouts sont en cours. Annulez-en un d'abord.
error-pending-unknown = Cet appareil n'attend plus d'appairage.
error-identify-unsupported = Cet appareil ne prend pas en charge l'identification.
error-satellite-offline = Ce satellite n'est pas connecté en ce moment.
error-wake-model-too-large = Ce modèle est trop gros : un modèle de mot de réveil fait au plus 20 Mo.
error-wake-model-unknown = Aucun modèle de mot de réveil à retirer.
error-update-unsupported = Cet appareil ne prend pas en charge les mises à jour.
error-update-unavailable = Ce satellite n'a trouvé aucune nouvelle version.
error-satellite-unknown = Ce satellite n'est pas appairé.
error-executor-unknown = Cet exécutant n'est pas dans la configuration.
error-executors-unreachable = Les exécutants ne peuvent pas joindre Nestor : il faut une public_url pour l'admin et NESTOR_SECRET_KEY.
error-task-unknown = Cette tâche n'existe pas ou est déjà terminée.
error-task-not-stopped = La tâche n'a pas pu être arrêtée pour cette consigne : réessayez dans un instant.
error-executor-unavailable = L'exécutant de cette tâche n'est plus branché : elle ne peut plus recevoir de consigne.
error-do-not-disturb-unknown = Ce « ne pas déranger » est déjà terminé.
error-alert-unknown = Cette alerte n'existe pas ou est déjà terminée.
error-confirmation-unknown = Cette demande n'attend plus votre accord : déjà répondue, ou expirée.
error-memory-unknown = Souvenir introuvable.
error-unknown-place = Cette place n'existe pas : people/<personne>, home, household, projects/<nom> ou topics/<nom>.
error-memory-shared = Seuls les administrateurs modifient les souvenirs communs.
error-empty-memory = Un souvenir ne peut pas être vide. Pour l'effacer, oubliez-le.
error-attachment-unknown = Ce fichier n'est pas disponible.
error-journal-entry-unknown = Entrée du journal introuvable.
error-live-stream-unknown = Ce flux en direct est fermé : la page en rouvre un toute seule.
error-media-camera-off = { $off ->
    [quiet_hours] La caméra de cet appareil ne filme pas pendant ses heures calmes.
    [someone_home] La caméra de cet appareil ne filme pas tant qu'une des personnes choisies est à la maison.
   *[other] La caméra de cet appareil est coupée.
}
error-privacy-needs-presence = Couper une caméra quand quelqu'un est à la maison demande la présence de Home Assistant, qui n'est pas configurée.
error-media-forbidden = Vous n'avez pas le droit de regarder cet appareil ni d'appeler par lui.
error-media-off = Regarder et appeler demandent l'extra media sur ce serveur.
error-media-offline = Cet appareil n'est pas connecté, ou il n'a pas répondu.
error-media-unable = Cet appareil ne peut pas faire ça : il ne filme pas, ou il ne peut pas à la fois entendre et jouer du son.
error-media-unreachable = Cet appareil a répondu, mais ne joint pas Nestor en direct depuis son réseau : il faut un relais (TURN) joignable des deux côtés.
error-cross-origin = Requête refusée : elle ne vient pas de cette admin.
error-person-unknown = Cette personne ne fait pas partie du foyer.
error-config-unavailable = Nestor n'a pas été lancé avec un fichier de configuration : rien à modifier.
error-no-secret-key = NESTOR_SECRET_KEY n'est pas définie : impossible de stocker des secrets.
error-config-invalid = La configuration est inutilisable ({ $count ->
    [one] un problème
   *[other] { $count } problèmes
}) : rien n'a été écrit.
error-config-history-unknown = Version de configuration introuvable.
error-secret-in-use = Ce secret sert encore à { $paths } : retirez d'abord ces références.
error-secret-unknown = Ce secret n'est pas défini.
error-restart-unconfirmed = Confirmez le redémarrage : les conversations en cours seront coupées un instant.
error-update-unconfirmed = Confirmez la mise à jour : Nestor redémarre une fois installée.
error-update-not-installable = Cette version ne peut pas être installée d'ici.

error-voices-off = La reconnaissance des voix est désactivée : choisissez un modèle sous voices dans la configuration.
error-voice-not-yours = Chacun enregistre sa propre voix. Un propriétaire peut le faire pour quelqu'un sans compte.
error-audio-format = L'enregistrement doit être un WAV mono 16 bits à 16 kHz.
error-chat-message-unknown = Ce message ne fait pas partie de votre fil.
error-chat-needs-person = Ce compte n'est lié à personne du foyer : demandez à un administrateur de le relier à une personne.
error-chat-off = Le chat est désactivé : ajoutez un canal de type web sous channels dans la configuration.
