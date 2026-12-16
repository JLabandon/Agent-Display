package com.android.server.display;

import java.util.List;

import static com.android.server.display.AgentDisplayWindowEpoch.Receipt.*;

public final class JournalCheck {
    private static void require(boolean passed) {
        if (!passed) throw new AssertionError("unexpected journal state");
    }

    public static void main(String[] args) {
        var journal = new AgentDisplayJournal(3);
        journal.record("WIDGET", 10, 20, "THINK", 2);
        long pullRevision = journal.revision();
        journal.record("WINDOW", 30, 40, "THINK", 2);
        journal.record("DISPLAY", 50, 60, "THINK", 2);
        // Both changes occurred before subscribe READY. A late resubscribe sees the same history.
        require(journal.after(pullRevision).stream().map(AgentDisplayJournal.Event::kind)
                .toList().equals(List.of("WINDOW", "DISPLAY")));
        require(journal.after(pullRevision).get(0).sourceNs() == 30);
        journal.record("WIDGET", 70, 80, "THINK", 2);
        require(journal.after(pullRevision).size() == 3);
        try {
            journal.after(0);
            throw new AssertionError("overflow hidden");
        } catch (IllegalStateException expected) {
            require("EVENT_HISTORY_OVERFLOW".equals(expected.getMessage()));
        }
        try {
            journal.after(5);
            throw new AssertionError("future cursor accepted");
        } catch (IllegalArgumentException expected) {
            require("REVISION_IN_FUTURE".equals(expected.getMessage()));
        }
        require(journal.after(4).isEmpty());
        System.out.println("Journal replay, reconnect, overflow and invalid cursor checks passed");

        var source = new AgentDisplayWindowEpoch(7);
        require(source.stamp() == null);
        require(source.receive(7, 1, "A") == FIRST);
        require(source.stamp() == null);
        source.acknowledge(6, 1);
        require(source.stamp() == null);
        source.acknowledge(7, 1);
        var captureStart = source.stamp();
        require(source.receive(7, 3, "A") == GAP);
        require(source.stamp().equals(captureStart));
        require(source.receive(7, 2, "B") == CHANGED);
        require(source.receive(7, 3, "A") == CHANGED);
        require(!source.stamp().equals(captureStart));
        require(source.stamp().digest().equals(captureStart.digest()));
        require(source.receive(7, 2, "B") == STALE);
        require(source.receive(7, 3, "A") == STALE);
        require(source.receive(7, 4, "A") == REPEATED);
        var restarted = new AgentDisplayWindowEpoch(8);
        require(restarted.receive(7, 5, "old window") == STALE);
        restarted.acknowledge(8, 1);
        require(restarted.stamp() == null);
        require(restarted.receive(8, 1, "new window") == FIRST);
        require(restarted.stamp().epoch() == 8);
        System.out.println("Epoch, readiness, ordered A→B→A, in-flight capture, and restart checks passed");
    }
}
