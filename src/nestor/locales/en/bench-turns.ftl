bench-turns-description = when the voice decides a person is done speaking, on recordings: sentences cut in two, latency, cost
bench-turns-no-header = the dataset must start with {"{"}"dataset": "turns", "version": <number>, "audio": <folder>{"}"}
bench-turns-bad-case = case { $case }: a WAV file next to the dataset, a kind (plain, pauses or reading) and complete (true or false) are required
bench-turns-bad-audio = { $path } is not a 16 kHz mono 16-bit WAV file
bench-turns-cut-pauses = sentences with pauses cut in two
bench-turns-cut-plain = sentences said in one go cut in two
bench-turns-ends-per-minute-reading = ends inside read passages, per minute of speech
bench-turns-latency-p50 = end of turn after the end of speech, median
bench-turns-latency-p90 = end of turn after the end of speech, 90th percentile
bench-turns-never-ended = complete sentences whose turn never ended
bench-turns-hanging-wait-p50 = wait after a sentence left hanging, median
bench-turns-inference-p50 = Smart Turn inference on this machine, median
bench-turns-cut = Cut too early
bench-turns-cut-detail = { $ends ->
    [one] ended once before the speech was over
   *[other] ended { $ends } times before the speech was over
}
