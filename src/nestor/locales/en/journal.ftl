# The admin's journal: one sentence per event (`journal-*`), its detail (`journal-detail-*`) and its kind.
# Plugins ship `journal-<event type, dots and underscores as dashes>` for their own events.

journal-other = { $type }

journal-user-said = { $known ->
    [no] Someone said
   *[yes] { $by ->
        [voice] { $person } said (voice recognised)
        [said] { $person } said (name given)
       *[other] { $person } said
    }
}
journal-notification-turn = For { $assistant }: { journal-subject }
journal-assistant-answered = { $assistant } answered
journal-assistant-interrupted = { $assistant } answered (interrupted)
journal-answer-withheld = { $checked ->
    [yes] { $assistant } kept silent: its listening filter heard nobody speak to it
   *[no] { $assistant } kept silent: it was not spoken to
}
journal-handled-at-home = { $outcome ->
    [acted] Done by the home system, without a word
   *[failed] The home system could not do it
}
journal-passed-by-home = { $reason ->
    [guarded] Left to the model: it needs the person's go-ahead
    [unreachable] Left to the model: the home system could not be asked
    [question] Left to the model: a question, which takes words
   *[not_understood] Left to the model: the home system did not understand
}
journal-reacted = { $who } reacted { $emoji }
journal-reaction-removed = { $who } took a reaction away
journal-answer-abandoned = { $assistant } stopped writing
journal-answer-failed = { $assistant } could not answer: no model answered
journal-answer-cut = Answer interrupted
journal-model-fell-back = { $model } failed: { $fallback } takes over
journal-answer-voiced = { $assistant } answered with a voice message
journal-answer-files = { $count ->
    [one] { $assistant } sent a file with its answer
   *[other] { $assistant } sent { $count } files with its answer
}
journal-detail-heard = Heard: { $heard }
journal-conversation-compacted = Start of a long conversation summarized for { $assistant }

journal-tool-called = Tool { $tool } called
journal-tool-completed = Tool { $tool } finished in { NUMBER($seconds, maximumFractionDigits: 1) } s
journal-tool-failed = Tool { $tool } failed
journal-tool-deferred = Tool { $tool } still running: its result will come back
journal-tool-returned = Tool { $tool } answered after { NUMBER($seconds, maximumFractionDigits: 0) } s
journal-tool-returned-failed = Tool { $tool } failed after { NUMBER($seconds, maximumFractionDigits: 0) } s
journal-tool-result-stored = Long result kept aside ({ NUMBER($size) } characters)
journal-tool-result-delivered = Result of tool { $tool } passed on

journal-task-created = Task { $task } opened with { $executor }: { $title }
journal-task-renamed = Task { $task } renamed: { $title }
journal-task-archived = Task { $task } archived
journal-task-turn-started = Task { $task }: new instruction
journal-task-turn-attached = Task { $task } picked up by the executor
journal-task-turn-step = Task { $task }: new step
journal-task-turn-retried = Task { $task } started again in a new session: its executor had lost the previous one
journal-task-steered = Task { $task } { $taken ->
    [yes] reoriented while it worked
   *[no] stopped for a new instruction
}
journal-task-turn-stop-requested = Stop requested for task { $task }
journal-task-turn-ended = Task { $task } { $status ->
    [completed] came back
    [asked] asks a question
    [failed] failed
    [stopped] stopped
   *[other] { $status }
} ({ NUMBER($seconds, maximumFractionDigits: 0) } s)
journal-task-turn-delivered = What task { $task } came back with was passed on
journal-task-turn-file-added = Task { $task }: a file handed back
journal-task-noted = Task { $task }: a note kept
journal-task-reminded = Task { $task } still waits for an answer: reminder sent
journal-executor-called = { $ok ->
    [yes] { $executor } used { $tool }
   *[no] { $executor } was refused { $tool }
}
journal-executor-key-issued = New key for { $executor }
journal-executor-key-revoked = Key of { $executor } revoked

journal-subject = { $subject ->
    [task] task { $id } { $status ->
        [completed] completed
        [failed] failed
        [cancelled] cancelled
       *[other] { $status }
    }
    [alert] alert { $id }
    [tool] result of a tool{ $status ->
        [failed] {" "}(failed)
       *[other] {""}
    }
    [message] message { $id }{ $status ->
        [undelivered] {" "}not delivered
       *[other] {""}
    }
   *[confirmation] confirmation { $id }{ $status ->
        [done] {" "}carried out
       *[other] {""}
    }
}{ $follow_up ->
    [yes] {" "}(follow-up)
   *[no] {""}
}
journal-delivery-considered = { $known ->
    [no] Message
   *[yes] Message for { $person }
}: { journal-subject }
journal-delivered = Message passed on: { journal-subject }
journal-delivery-withheld = Nothing to tell: { journal-subject }
journal-message-requested = Message from { $by } for { $to }
journal-message-delivered = Message { $id } delivered
journal-message-undelivered = Message { $id } not delivered
journal-push-subscribed = { $login } turned notifications on for { $device }
journal-push-unsubscribed = { $login } turned notifications off for { $device }
journal-push-expired = Notifications of { $login } no longer reach { $device }: forgotten
journal-push-sent = { $reached ->
    [0] Notification for { $login } reached no device
    [one] Notification for { $login } on one device
   *[other] Notification for { $login } on { $reached } devices
}{ $failed ->
    [0] {""}
    [one] , one did not answer
   *[other] , { $failed } did not answer
}
journal-delivery-failed = Message not passed on: { journal-subject }
journal-detail-plan = Planned: { $way ->
    [spoken] aloud on { $spoken }
    [written] in writing on { $written }
    [both] aloud on { $spoken }, then in writing on { $written }
   *[none] nowhere
}
journal-detail-tried = { $count ->
    [0] Tried: no channel available
   *[other] Tried: { $tried }
}

journal-alert-created = { $trigger ->
    [at] Alert set for a moment: { $title }
    [times] Recurring alert set: { $title }
   *[events] Alert set on { $kinds }: { $title }
}
journal-alert-sorted = { $unsorted ->
    [yes] “{ $item }” not sorted: the model did not answer
   *[no] { $matched ->
        [0] “{ $item }” checked against { $asked } { $asked ->
            [one] alert
           *[other] alerts
        }: none match
       *[other] “{ $item }” checked against { $asked } { $asked ->
            [one] alert
           *[other] alerts
        }: { $matched } matched
    }
}
journal-alert-rang = Alert { $alert } rang: { $cause ->
    [due] its time came
    [event] the event { $kind } arrived (“{ $item }”)
   *[match] “{ $item }” matched
}
journal-alert-ended = Alert { $alert } { $reason ->
    [rang] ended: it rang
    [cancelled] cancelled
    [expired] expired
    [left] ended: whoever set it left the household
   *[done] ended: nothing left to ring it
}

journal-memory-place = { $shelf ->
    [home] the house
    [household] the household
   *[other] { $name }
}
journal-memory-recorded = { $drawn ->
    [yes] Memory drawn from a conversation, in { journal-memory-place }
   *[no] { $kept ->
        [yes] Task note kept as a memory, in { journal-memory-place }
       *[no] Memory recorded in { journal-memory-place }
    }
}
journal-memory-corrected = { $merged ->
    [0] Memory corrected
    [one] Memory merged with another during the nightly upkeep
   *[other] Memory merged with { $merged } others during the nightly upkeep
}
journal-memory-moved = Memory moved to { journal-memory-place }
journal-memory-forgotten = Memory forgotten
journal-memory-retired = { $reason ->
    [ended] { $tie ->
        [task] Memory retired: its task ended
       *[other] Memory retired: what it was tied to ended
    }
    [merged] Memory merged into another
   *[stale] Memory retired as outdated
}
journal-memory-upkept = { $failed ->
    [0] Nightly upkeep of the memories: { $merged } merged, { $retired } retired
   *[other] Nightly upkeep of the memories: { $merged } merged, { $retired } retired, { $failed } places not read
}
journal-episode-summarized = { $kept ->
    [yes] Conversation summarized
   *[no] Conversation with nothing to keep
}

journal-connection-created = Account { $account } connected ({ $kind })
journal-connection-changed = Connection { $connection } { $status ->
    [connected] connected
    [needs_reauth] needs reauthorising
    [error] in error
   *[other] { $status }
}
journal-connection-removed = Connection { $connection } removed

journal-presence-changed = { $where ->
    [away] { $person } is no longer home
    [room] { $person } is in the { $room }
    [home] { $person } is home
   *[unknown] { $person }: location unknown
}

journal-satellite-pairing-requested = Satellite { $device } ({ $model }, { $room }) asks to pair
journal-detail-declares = { $count ->
    [0] Declares: no capability
   *[other] Declares: { $capabilities }
}
journal-satellite-paired = { $proof ->
    [enrollment_code] Satellite { $device } paired with an enrollment code ({ $room })
   *[device_code] Satellite { $device } paired with its code ({ $room })
}
journal-detail-allowed = { $count ->
    [0] Allowed: no capability
   *[other] Allowed: { $capabilities }
}
journal-satellite-revoked = Satellite { $device } revoked
journal-satellite-media-access = { $device }: { $viewers ->
    [0] nobody but the owners may watch it
    [one] one person may watch it
   *[other] { $viewers } people may watch it
}, { $callers ->
    [0] nobody but the owners may call through it
    [one] one may call through it
   *[other] { $callers } may call through it
}, camera { $camera ->
    [off] off
   *[on] on
}
journal-media-opened = { $purpose ->
    [call] Call through { $device } ({ $room })
   *[view] Watching { $device } ({ $room })
}
journal-media-closed = { $device }: session ended after { $seconds } s, { $reason ->
    [timed_out] its longest duration passed
    [signed_out] its viewer signed out
    [access_changed] its viewer was no longer allowed
    [camera_off] { $off ->
        [quiet_hours] the camera's quiet hours began
        [someone_home] someone the camera is off for came home
       *[other] the camera was switched off
    }
    [device_left] the device left
    [unreachable] no live path to Nestor (no relay, or one out of reach)
    [failed] it could not be set up
   *[closed] closed
}
journal-media-snapshot = Picture taken by { $device } ({ $room })
journal-satellite-connected = Satellite { $device } connected ({ $room })
journal-satellite-disconnected = Satellite { $device } disconnected ({ $room }): { $reason ->
    [left] it closed its link
    [replaced] a newer link took over
    [revoked] its pairing was revoked
    [stopped] the core stopped
   *[lost] the connection was lost
}
journal-satellite-audio-connected = { $device }: audio connected ({ $room })
journal-satellite-audio-disconnected = { $reason ->
    [unreachable] { $device }: its audio found no live path to Nestor, no relay or one out of reach ({ $room })
   *[closed] { $device }: audio disconnected ({ $room })
}
journal-satellite-woke = { $by ->
    [word] { $device } heard its wake word ({ $room })
    [listen] { $device } listens for the answer ({ $room })
   *[manual] { $device } was woken by hand ({ $room })
}
journal-detail-wake-word = “{ $word }”, confidence { NUMBER($score, style: "percent") }
journal-satellite-slept = { $device } stopped listening ({ $room }): { $reason ->
    [ended] the conversation was closed
    [no_speech] { $turn ->
        [yes] nothing more was said
       *[no] nobody spoke
    }
    [cancelled] cut on the device
   *[lost] connection lost
}
journal-satellite-wake-word = { $engine ->
    [model] { $device } listens for “{ $word }” with its model ({ $room })
    [keywords] { $device } listens for “{ $word }” as keywords ({ $room })
   *[none] { $device } has no wake word engine: it wakes by hand ({ $room })
}
journal-wake-word-set = Wake word set to “{ $word }”
journal-wake-model-added = Wake word model added for “{ $word }” ({ $format })
journal-wake-model-removed = Wake word model removed
journal-satellite-answers = { $device }: { $awaits ->
    [yes] { $assistant } may wait for an answer here
   *[no] { $assistant } no longer waits for an answer here
}
journal-detail-software = { $name } { $version }
journal-satellite-update-requested = { $device }: update from { $running } to { $target } requested
journal-satellite-update-reported = { $state ->
    [available] { $device }: version { $target } available
    [installing] { $device } is installing { $target }
    [failed] { $device }: { $target } failed, back to the previous version
   *[current] { $device } is up to date
}
journal-satellite-addition-started = { $proof ->
    [enrollment_code] Enrollment code created for a satellite
   *[device_code] Adding a satellite by its code
}
journal-satellite-addition-completed = Satellite { $device } added
journal-satellite-addition-cancelled = Satellite addition cancelled
journal-satellite-addition-expired = Satellite addition expired
journal-satellite-enrollment-refused = { $reason ->
    [expired] { $device } presented an expired enrollment code
    [used] { $device } presented an already used enrollment code
    [cancelled] { $device } presented a cancelled enrollment code
   *[unknown] { $device } presented a wrong enrollment code
}
journal-satellite-identify-requested = { $device }: identify requested
journal-person-detected = { $count ->
    [one] { $count } person seen by { $device } ({ $room })
   *[other] { $count } people seen by { $device } ({ $room })
}
journal-detail-confidence = Confidence: { NUMBER($confidence, style: "percent") }
journal-account-created = Account { $login } created ({ role-name })
journal-account-role-changed = Account { $login }: role { role-name }
journal-account-disabled = Account { $login } disabled
journal-account-enabled = Account { $login } re-enabled
journal-account-password-changed = Password of { $login } changed
journal-account-locale-changed = { $chosen ->
    [no] Account { $login }: household language
   *[yes] Account { $login }: language { $locale }
}
journal-account-invited = { $known ->
    [no] Invitation ({ role-name })
   *[yes] Invitation ({ role-name }) for { $person }
}
journal-invitation-revoked = Invitation { $invitation } withdrawn
journal-login-succeeded = { $login } signed in
journal-login-failed = { $known ->
    [no] Sign-in refused: { $reason ->
        [wrong-password] wrong password
        [unknown-login] unknown login
        [disabled] account disabled
       *[other] { $reason }
    }
   *[yes] Sign-in refused to account { $login }: { $reason ->
        [wrong-password] wrong password
        [unknown-login] unknown login
        [disabled] account disabled
       *[other] { $reason }
    }
}

journal-speaker-declared = { $person } gave their name
journal-voice-enrolled = { $person }'s voice recorded
journal-voice-forgotten = { $learned ->
    [yes] Learning of { $person }'s voice erased
   *[no] { $person }'s voice erased
}
journal-voice-learning = { $learning ->
    [yes] Learning of { $person }'s voice turned on
   *[no] Learning of { $person }'s voice turned off
}
journal-confirmation-requested = Confirmation asked of { $person }: { $tool }
journal-confirmation-answered = { $approved ->
    [yes] Confirmed in writing
   *[no] Refused in writing
}

journal-behavior-changed = State: { $behavior ->
    [idle] at rest
    [listening] listening
    [thinking] thinking
    [speaking] speaking
   *[other] { $behavior }
}
journal-expression-requested = Expression: { $expression ->
    [joy] joy
    [sigh] sigh
    [thoughtful] thoughtful
    [whisper] whisper
    [excited] excited
    [ahem] ahem
   *[other] { $expression }
}

journal-config-changed = { $restored ->
    [yes] Earlier configuration restored { $via ->
        [cli] from the command line
       *[admin] by { $login }
    }
   *[no] Configuration changed { $via ->
        [cli] from the command line
       *[admin] by { $login }
    }
}
journal-detail-settings = { $count ->
    [one] Setting: { $paths }
   *[other] Settings: { $paths }
}
journal-secret-changed = { $removed ->
    [yes] Secret { $name } deleted
   *[no] Secret { $name } set
} { $via ->
    [cli] from the command line
   *[admin] by { $login }
}
journal-system-restart-requested = Restart requested { $via ->
    [cli] from the command line
   *[admin] by { $login }
}
journal-system-update-requested = Update from { $running } to { $target } requested { $via ->
    [cli] from the command line
   *[admin] by { $login }
}
journal-system-update-failed = { $target } failed to install: Nestor stays on its version
journal-usage-recorded = { $consumer } for { usage-purpose }: { USD($cost) }
journal-usage-unknown = { $consumer } for { usage-purpose }: cost unknown
journal-do-not-disturb-started = Do not disturb: { $where ->
    [home] the whole home
   *[rooms] { $rooms }
}
journal-do-not-disturb-ended = { $reason ->
    [expired] Do not disturb over, at its time
   *[ended] Do not disturb ended
}
