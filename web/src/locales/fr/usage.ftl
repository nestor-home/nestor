## Coûts : ce que coûtent les appels aux modèles, d'un coup d'œil et jusqu'à l'appel.

usage-title = Coûts
usage-glance = La période en bref
usage-range = Période
usage-range-today = Aujourd'hui
usage-range-7d = 7 jours
usage-range-30d = 30 jours
usage-range-month = Ce mois-ci
usage-range-90d = 90 jours
usage-split = Répartir par
usage-filter-remove = Retirer le filtre { $value }
usage-filter-clear = Tout effacer

usage-spent-today = Dépensé aujourd'hui
usage-spent-7d = Dépensé sur 7 jours
usage-spent-30d = Dépensé sur 30 jours
usage-spent-month = Dépensé ce mois-ci
usage-spent-90d = Dépensé sur 90 jours
usage-vs-before = contre { $spent } la période d'avant
usage-no-before = Rien dépensé la période d'avant
usage-month-end = Fin du mois
usage-month-so-far = { $spent } jusqu'ici
usage-per-conversation = Par conversation
usage-conversations = { $count ->
    [one] { $count } conversation
   *[other] { $count } conversations
}
usage-calls = Appels
usage-calls-count = { $count ->
    [one] { $count } appel
   *[other] { $count } appels
}
usage-unknown-calls = { $count ->
    [one] { $count } de coût inconnu
   *[other] { $count } de coût inconnu
}
usage-all-known = Tous les coûts sont connus
usage-cache = Lu en cache
usage-input-tokens = sur { $tokens } tokens en entrée

usage-over-time = Dans le temps
usage-other = { $count ->
    [one] 1 autre
   *[other] { $count } autres
}
usage-who = Qui
usage-models = Modèles
usage-what = Pour quoi
usage-when = Quand
usage-channels = Canaux
usage-more = { $count } de plus
usage-less = Moins
usage-empty = Aucun appel sur cette période.
usage-own-work = { $assistant }, de lui-même
usage-no-channel = En arrière-plan

usage-sources = D'où viennent les chiffres
usage-show-them = Les voir

usage-prices = Tarifs
usage-price-missing = Aucun prix connu : ajoutez-en un dans la configuration du modèle
usage-source-reported = Facturé par le fournisseur, appel par appel
usage-source-local = Gratuit, sur la machine de la maison
usage-source-config = Votre tarif, dans la configuration
usage-source-catalogue = Liste publique des prix du { $date }
usage-rate-input_tokens = { $price } / M en entrée
usage-rate-cached_input_tokens = { $price } / M en cache
usage-rate-cache_write_tokens = { $price } / M écrits en cache
usage-rate-output_tokens = { $price } / M en sortie
usage-rate-characters = { $price } / M caractères
usage-rate-audio_seconds = { $price } / min entendue
usage-rate-images = { $price } / image
usage-rate-requests = { $price } / appel

usage-calls-title = Appels
usage-calls-more = Voir plus
usage-call-kind = Appel à { $consumer }
usage-call-cost = Coût
usage-call-journal = Ouvrir dans le journal
usage-call-who = Pour
usage-call-where = Où
usage-medium-spoken = à l'oral
usage-medium-written = à l'écrit
usage-call-model = Modèle
usage-call-provider = Fournisseur
usage-call-outcome = Issue
usage-call-origin = Lancé par
usage-call-units = Consommé
usage-call-prompt = Ce que portait la requête
usage-call-prompt-stable = Instructions
usage-call-prompt-household = Foyer et souvenirs
usage-call-prompt-turn = Ce tour
usage-call-prompt-tools = { $count ->
    [one] Un outil
   *[other] { $count } outils
}
usage-call-chars = { $count ->
    [one] { $count } caractère
   *[other] { $count } caractères
}
