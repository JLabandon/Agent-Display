package com.android.server.display;

import static com.android.server.display.AgentDisplayPhase.Stage.ACT;
import static com.android.server.display.AgentDisplayPhase.Stage.OBSERVE;
import static com.android.server.display.AgentDisplayPhase.Stage.THINK;

public final class PhaseCheck {
    private static void require(boolean pass) {
        if (!pass) throw new AssertionError("unexpected phase state");
    }

    private static void reject(String expected, Runnable call) {
        try {
            call.run();
            throw new AssertionError("missing " + expected);
        } catch (IllegalArgumentException | IllegalStateException rejected) {
            require(expected.equals(rejected.getMessage()));
        }
    }

    private static void append(AgentDisplayJournal journal, AgentDisplayPhase phase) {
        journal.record("WIDGET", journal.revision(), journal.revision(), phase.stage().name(),
                phase.seq());
    }

    private static AgentDisplayPhase connected() {
        var phase = new AgentDisplayPhase();
        phase.connect(true);
        return phase;
    }

    private static void twoRounds() {
        var phase = connected();
        var initial = phase.pull(1, null);
        phase.think(1, 4, 4, 0, true);
        require(!phase.current(initial) && phase.seq() == 2);
        var first = phase.admitAct(2);
        require(first.seq() == 3 && phase.stage() == ACT);
        phase.finishAct(first, "a", false);
        reject("AFTER_ACTION_REQUIRED", () -> phase.pull(4, "b"));
        require(phase.current(phase.pull(4, "a")));
        phase.think(4, 8, 8, 0, true);
        var second = phase.admitAct(5);
        phase.finishAct(second, "b", false);
        require(phase.pull(7, "b").stage() == OBSERVE);
        phase.stop();
        require(phase.nextPush() == null);
        reject("SESSION_STOPPED", () -> phase.think(7, 8, 8, 0, true));
    }

    private static void observeBoundary() {
        var phase = connected();
        var journal = new AgentDisplayJournal(8);
        var pull = phase.pull(1, null);
        append(journal, phase);
        require(phase.current(pull) && phase.nextPush() == null);
        long snapshot = journal.revision();
        append(journal, phase);
        phase.think(1, snapshot, journal.revision(), 0, true);
        require(phase.baseline() == 1 && phase.openingHead() == 2);
        require(journal.after(phase.baseline()).get(0).phase().equals("OBSERVE"));
        require(phase.nextPush().stage() == THINK);
    }

    private static void individualEvents() {
        var phase = connected();
        var journal = new AgentDisplayJournal(8);
        phase.think(1, 0, 0, 0, true);
        append(journal, phase);
        var old = journal.after(0).get(0);
        var slowCaptureTicket = phase.nextPush();
        append(journal, phase);
        require(phase.current(slowCaptureTicket));
        require(old.revision() < journal.revision());
        require(journal.after(0).size() == 2);
        require(journal.after(old.revision()).get(0).revision() == 2);
        var history = new AgentDisplayHistory();
        history.open(phase.seq(), 0, 0, 0, true);
        history.endWrite(history.startWrite(1, 0), 1, true);
        history.endWrite(history.startWrite(2, 0), 2, true);
        require(history.resume(2, 2, 0) == 2);
    }

    private static void gateBoundaries() {
        var phase = connected();
        phase.think(1, 9, 9, 0, true);
        require(AgentDisplayPhase.stale(9, 10) && phase.stage() == THINK);
        require(phase.nextPush() != null);
        var admitted = phase.admitAct(2);
        require(!phase.inputCurrent(admitted, 10, 11, true, true));
        phase.finishAct(admitted, null, false);
        require(phase.pull(4, null).stage() == OBSERVE);
        phase.think(4, 11, 11, 0, true);
        admitted = phase.admitAct(5);
        require(phase.inputCurrent(admitted, 11, 11, true, true));
        require(phase.inputCurrent(admitted, 11, 12, true, false));
        phase.finishAct(admitted, "a", false);
    }

    private static void actOverflow() {
        for (int count : new int[] {30, 40}) {
            var phase = connected();
            var journal = new AgentDisplayJournal(32);
            phase.think(1, 0, 0, 0, true);
            var input = phase.admitAct(2);
            int actPushGrants = 0;
            for (int i = 0; i < count; i++) {
                append(journal, phase);
                if (phase.nextPush() != null) actPushGrants++;
                require(phase.inputCurrent(input, 0, journal.revision(), true, false));
            }
            require(actPushGrants == 0 && journal.revision() == count);
            if (count > 32) reject("EVENT_HISTORY_OVERFLOW", () -> journal.after(0));
            phase.finishAct(input, "scroll", false);
            require(phase.pull(4, "scroll").stage() == OBSERVE);
            long snapshot = journal.revision();
            phase.think(4, snapshot, snapshot, 0, true);
            require(phase.coveredAfter() == 0 && phase.baseline() == count);
            append(journal, phase);
            var history = new AgentDisplayHistory();
            history.open(phase.seq(), count, count, 0, true);
            require(history.resume(2, 0, journal.expiredThrough()) == count);
            require(journal.after(phase.baseline()).get(0).revision() == count + 1);
            System.out.printf("ACT changes=%d, Push grants=%d, coverage=(0,%d], next event=%d%n",
                    count, actPushGrants, snapshot, count + 1);
            if (count > 32) {
                for (int i = 0; i < 33; i++) append(journal, phase);
                reject("EVENT_HISTORY_OVERFLOW", () -> history.resume(5, count, journal.expiredThrough()));
                System.out.println("THINK overflow detected");
            }
        }
    }

    private static void oldTickets() {
        var phase = connected();
        phase.think(1, 0, 0, 0, true);
        var queued = phase.nextPush();
        var capturing = phase.nextPush();
        var writing = phase.nextPush();
        var action = phase.admitAct(2);
        reject("PHASE_CHANGED", () -> phase.check(queued));
        reject("PHASE_CHANGED", () -> phase.check(capturing));
        require(!phase.current(writing));
        phase.finishAct(action, "x", false);
        var pull = phase.pull(4, "x");
        require(phase.current(pull) && !phase.current(writing));
    }

    private static void controlAndRecovery() {
        var phase = new AgentDisplayPhase();
        reject("ACT_WRONG_PHASE", () -> phase.admitAct(1));
        reject("PUSH_SUBSCRIBER_REQUIRED", () -> phase.think(1, 0, 0, 0, true));
        phase.think(1, 0, 0, 0, false);
        require(phase.nextPush() == null);
        reject("PULL_WRONG_PHASE", () -> phase.pull(2, null));
        var action = phase.admitAct(2);
        reject("PHASE_CHANGED", () -> phase.admitAct(2));
        reject("ACT_WRONG_PHASE", () -> phase.admitAct(3));
        reject("PULL_WRONG_PHASE", () -> phase.pull(3, "x"));
        phase.finishAct(action, "x", true);
        require(phase.recovery() && phase.pull(4, "x").stage() == OBSERVE);
        reject("THINK_WRONG_PHASE", () -> phase.think(4, 1, 1, 0, false));
        phase.stop();
        reject("SESSION_STOPPED", () -> phase.pull(4, "x"));

        var reconnect = connected();
        reconnect.think(1, 3, 3, 0, true);
        var ticket = reconnect.nextPush();
        var history = new AgentDisplayHistory();
        history.open(reconnect.seq(), 3, 3, 3, true);
        history.endWrite(history.startWrite(4, 0), 4, true);
        reconnect.connect(false);
        require(reconnect.nextPush() == null);
        reject("PUSH_DISCONNECTED", () -> reconnect.admitAct(2));
        reconnect.connect(true);
        require(history.resume(2, 4, 0) == 4);
        reject("INVALID_PHASE_CURSOR", () -> history.resume(2, 5, 0));
    }

    private static void isolation() {
        var a = connected();
        var b = connected();
        a.think(1, 0, 0, 0, true);
        b.think(1, 4, 4, 0, true);
        var bThink = b.nextPush();
        var aAction = a.admitAct(2);
        require(a.nextPush() == null && b.current(bThink));
        a.finishAct(aAction, "a", false);
        a.think(4, 8, 8, 0, true);
        var bAction = b.admitAct(2);
        require(a.nextPush().seq() == 5 && b.nextPush() == null);
        b.finishAct(bAction, "b", false);
        require(a.nextPush().seq() == 5 && b.pull(4, "b").seq() == 4);
    }

    public static void main(String[] args) {
        twoRounds();
        observeBoundary();
        individualEvents();
        gateBoundaries();
        actOverflow();
        oldTickets();
        controlAndRecovery();
        isolation();
        System.out.println("8 Java phase scenarios passed (R3-01/02/04–10)");
    }
}
