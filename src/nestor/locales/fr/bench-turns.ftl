bench-turns-description = quand la voix décide qu'une personne a fini de parler, sur des enregistrements : phrases coupées en deux, latence, coût
bench-turns-no-header = le jeu doit commencer par {"{"}"dataset": "turns", "version": <nombre>, "audio": <dossier>{"}"}
bench-turns-bad-case = cas { $case } : un fichier WAV à côté du jeu, un genre (plain, pauses ou reading) et complete (true ou false) sont requis
bench-turns-bad-audio = { $path } n'est pas un fichier WAV mono 16 bits à 16 kHz
bench-turns-cut-pauses = phrases avec des pauses coupées en deux
bench-turns-cut-plain = phrases dites d'une traite coupées en deux
bench-turns-ends-per-minute-reading = fins dans des passages lus, par minute de parole
bench-turns-latency-p50 = fin du tour après la fin de la parole, médiane
bench-turns-latency-p90 = fin du tour après la fin de la parole, 90e centile
bench-turns-never-ended = phrases complètes dont le tour n'a jamais fini
bench-turns-hanging-wait-p50 = attente après une phrase laissée en suspens, médiane
bench-turns-inference-p50 = inférence de Smart Turn sur cette machine, médiane
bench-turns-cut = Coupé trop tôt
bench-turns-cut-detail = { $ends ->
    [one] fini une fois avant la fin de la parole
   *[other] fini { $ends } fois avant la fin de la parole
}
