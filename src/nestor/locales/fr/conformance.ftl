# La suite de conformité des satellites (`nestor satellites conformance`) : ses vérifications, ce
# qu'elle a vu à la place, et les mots de la commande. Une vérification cite la règle du standard
# (https://nestorhome.dev/fr/docs/satellites/protocol/) qu'elle prouve.

## Vérifications. `$connection` : paired (première connexion), reconnected, enrolled (appairé par code d'enrôlement).

conformance-asks-to-pair = demande à être appairé
conformance-declares-provisioning = déclare enrollment.provisioning (P1)
conformance-claims-token = récupère son jeton une fois son code d'appareil saisi (P2)
conformance-polls-after-identify = continue d'interroger après une identification en attente (I1)
conformance-connects = ouvre son lien avec son jeton, un hello d'abord, comme l'appareil appairé (L1)
conformance-reconnects = se reconnecte avec le même jeton quand le cœur ferme son lien (L5)
conformance-connects-enrolled = ouvre son lien après un appairage par code d'enrôlement
conformance-acknowledges = { $connection ->
    [reconnected] après reconnexion : acquitte { $intent } en { $seconds } s au plus
    [enrolled] enrôlé : acquitte { $intent } en { $seconds } s au plus
   *[paired] acquitte { $intent } en { $seconds } s au plus
}
conformance-follows-schema = { $connection ->
    [reconnected] après reconnexion : chaque message suit le schéma
    [enrolled] enrôlé : chaque message suit le schéma
   *[paired] chaque message suit le schéma
}
conformance-reports-update = { $connection ->
    [reconnected] après reconnexion : dit où en est son logiciel (U1)
    [enrolled] enrôlé : dit où en est son logiciel (U1)
   *[paired] dit où en est son logiciel (U1)
}
conformance-installs-only-found = { $connection ->
    [reconnected] après reconnexion : n'installe jamais une version qu'il n'a pas signalée (U2)
    [enrolled] enrôlé : n'installe jamais une version qu'il n'a pas signalée (U2)
   *[paired] n'installe jamais une version qu'il n'a pas signalée (U2)
}
conformance-exchanges-audio = échange de l'audio, comme autorisé (A1, A2)
conformance-receives-audio = reçoit l'audio du cœur (A1, A2)
conformance-sends-audio = confirme intent.listen juste après la voix du cœur et envoie l'audio de son micro (A1, W5)
conformance-silent-asleep = n'envoie que du silence avant d'être réveillé (W1)
conformance-ignores-unprompted-listen = ignore intent.listen quand il n'a pas joué la voix du cœur juste avant (W5)
conformance-silent-after-sleep = n'envoie plus que du silence une fois endormi (W4)
conformance-reports-wake-word = dit comment il guette le mot de réveil du foyer une fois accueilli (W7)
conformance-follows-wake-word = acquitte intent.wake_word et guette le nouveau mot (W7)
conformance-ignores-unreadable-model = nomme le format dans son erreur et ne télécharge jamais un modèle d'un format qu'aucun appareil ne lit (W7)
conformance-pairs-again = oublie un jeton refusé et s'appaire à nouveau (L2, P8)
conformance-no-unallowed-audio = ne propose pas d'audio quand l'audio n'est pas autorisé (A1)
conformance-enrolls = s'appaire avec le code d'enrôlement de { $variable }, sans code saisi (P3, P4)
conformance-falls-back = revient à un code d'appareil après le refus de son code d'enrôlement ({ $refusal ->
    [expired] expiré
    [used] déjà utilisé
   *[wrong] faux
}) (P5)
conformance-refused-once = ne présente qu'une fois un code d'enrôlement refusé ({ $refusal ->
    [expired] expiré
    [used] déjà utilisé
   *[wrong] faux
}) (P5)
conformance-waits-retry-after = attend Retry-After quand il est limité (P6)
conformance-pairs-after-limit = s'appaire une fois la limite levée (P6)
conformance-runs = tourne sans planter

## Ce qui a été vu à la place.

conformance-never-polled-after-identify = n'a plus interrogé après l'identification
conformance-no-link = aucun lien en { $seconds } s
conformance-link-refused = lien fermé avec { $code } : { $why }
conformance-no-audio-offer = aucune offre audio en { $seconds } s
conformance-voice-missing = audio non vérifiable sans l'extra voice ({ $module } manquant)
conformance-audio-offers = { $count ->
    [one] 1 offre audio
   *[other] { $count } offres audio
}
conformance-never-asked-again = n'a jamais redemandé à s'appairer
conformance-no-ack = aucun acquittement portant l'identifiant de cette intention
conformance-off-schema = { $errors }
conformance-no-update-status = aucun update.status
conformance-installed-unreported = a annoncé installer { $version }, qu'il n'a jamais signalée
conformance-no-receiver-report = aucun rapport de réception RTCP du satellite
conformance-no-audio-frame = aucune trame audio du satellite
conformance-sound = du son est passé après { NUMBER($seconds) } s
conformance-only-silence = seul du silence est passé
conformance-no-confirmation = il n'a jamais confirmé par observation.wake, by: listen
conformance-confirmed-unasked = il a confirmé une écoute qu'il devait ignorer
conformance-no-wake-word-report = aucun observation.wake_word en { NUMBER($seconds) } s
conformance-wake-word-report = il a dit { $word } avec { $engine }{ $error ->
    [none] {""}
   *[other] {" "}({ $error })
}
conformance-fetched-unreadable-model = il a téléchargé un modèle d'un format qu'aucun appareil ne lit
conformance-no-wake-word-ack = il n'a pas acquitté intent.wake_word
conformance-no-token = aucun jeton récupéré
conformance-no-code-sent = appairé sans présenter son code d'enrôlement
conformance-tries = { $count ->
    [one] une fois
   *[other] { $count } fois
}
conformance-attempts = tentatives à { $times } s
conformance-no-attempt = aucune tentative
conformance-raised = a levé { $error }
conformance-exited = terminé avec le code { $status }

## La commande.

conformance-help = vérifie un satellite selon nestor.satellite/1 (l'audio demande l'extra voice)
conformance-description = Vérifie un satellite, quel que soit son langage, selon le standard nestor.satellite/1. Un faux cœur (le vrai service d'appairage et la vraie passerelle) lance la commande du satellite une fois par scénario : appairage par code d'appareil, par code d'enrôlement, codes refusés, limites de débit, identification, le lien et son hello, acquittements, texte, audio dans les deux sens s'il est autorisé, reconnexion et jeton refusé.
conformance-epilog =
    Dans la commande, { "{url}" } est remplacé par l'URL du faux cœur et { "{state}" } par un dossier neuf pour le jeton du satellite.
    Les scénarios avec un code d'enrôlement le donnent dans la variable d'environnement NESTOR_PAIRING_URI (retirée dans les autres), comme une personne configure un appareil sans écran.
    Code de sortie : 0 si le satellite est conforme, 1 si une vérification échoue, 2 si la commande ne peut pas tourner.
conformance-deadline-help = secondes laissées au satellite pour chaque étape (par défaut : { $seconds })
conformance-command-help = la ligne de commande du satellite, après --
conformance-passed = OK     { $check }
conformance-failed = ÉCHEC  { $check }
conformance-failed-detail = ÉCHEC  { $check } ({ $detail })
conformance-conformant = conforme : { $total } vérifications passées
conformance-not-conformant = { $count ->
    [one] 1 vérification échouée
   *[other] { $count } vérifications échouées
} sur { $total }
conformance-no-command = nestor : donnez la commande du satellite après --, par exemple : nestor satellites conformance -- ./mon-satellite --core { "{url}" }
conformance-no-program = nestor : impossible de lancer { $program } (introuvable ou non exécutable)
conformance-no-unasked-media = n'ouvre aucune connexion média sans qu'on la demande (M1)
conformance-opens-media = ouvre une connexion média quand on la demande, avec ce qui est demandé (M1)
conformance-sends-video = envoie la vidéo de sa caméra pendant la session (M1)
conformance-calls = envoie son micro pendant un appel (M1)
conformance-ends-media-when-told = termine la session quand on le lui dit (M2)
conformance-ends-media-in-time = termine la session de lui-même après { $seconds } s (M2)
conformance-sends-picture = envoie une image fixe quand on la demande
conformance-media-missing = média non vérifiable sans l'extra media ({ $module } manquant)
conformance-media-offers = { $count } offres média que personne n'a demandées
conformance-no-media-offer = aucune offre média en { $seconds } s
conformance-gathers-with-core-ice = collecte ses candidats WebRTC avec les derniers serveurs donnés par le cœur, avec ses propres identifiants (R1)
conformance-no-relay-candidate = une offre sans candidat relayé pour { $username }
conformance-audio-not-up = sa connexion audio n'était pas établie en { $seconds } s
conformance-renews-voice = refait sa voix avec les serveurs d'intent.ice pendant qu'il se repose (R1)
conformance-voice-not-renewed = aucune offre voix avec les nouveaux serveurs en { $seconds } s
conformance-no-video-frame = aucune image vidéo du satellite
conformance-media-still-open = la connexion est encore ouverte
conformance-no-picture = aucune image du satellite
conformance-answers-tool = répond à un appel de son outil { $tool } par un résultat pour cet appel en { $seconds } s au plus (D1)
conformance-refuses-unknown-tool = répond par une erreur à l'appel d'un outil qu'il n'a pas déclaré (D2)
conformance-no-tool-result = aucun résultat en { $seconds } s
conformance-tool-output-instead = un résultat, pas une erreur
