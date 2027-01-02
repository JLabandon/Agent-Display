package com.android.server.display;

import java.util.List;
import java.util.Map;
import static com.android.server.display.AgentDisplayFacts.*;

public class FactsCheck {
    private static void check(boolean condition) {
        if (!condition) throw new AssertionError();
    }

    public static void main(String[] args) {
        Target a = new Target(7, 1, 0, 0, 20, 20);
        Target b = new Target(9, 1, 40, 40, 60, 60);
        var base = new Layer(1, 0, 0, (x,y) -> true, Map.of(7, a));
        var old = List.of(base);
        var added = List.of(new Layer(1, 0, 0, base.touch(), Map.of(7, a, 9, b)));
        check(compare(old, added).equals(java.util.EnumSet.of(Kind.ADDED)));
        check(compare(old, old).isEmpty());
        check(compare(added, old).contains(Kind.LOST));
        var disabled = List.of(new Layer(1, 0, 0, base.touch(),
                Map.of(7, new Target(7, 0, 0, 0, 20, 20))));
        check(compare(old, disabled).contains(Kind.LOST));
        var shifted = List.of(new Layer(1, 0, 0, base.touch(),
                Map.of(7, new Target(7, 1, 0, 0, 11, 20))));
        check(compare(old, shifted).isEmpty());
        var replaced = List.of(new Layer(2, 0, 0, base.touch(), base.targets()));
        check(compare(old, replaced).contains(Kind.LOST));
        check(compare(old, List.of(new Layer(1, 11, 0, base.touch(), base.targets()))).contains(Kind.MOVED));
        check(compare(old, List.of(new Layer(1, 9, 0, base.touch(), base.targets()))).isEmpty());
        var overlay = new Layer(2, 0, 0, (x,y) -> x < 30, Map.of());
        check(compare(old, List.of(overlay, base)).contains(Kind.BLOCKED));
        check(compare(old, List.of(new Layer(2, 0, 0, (x,y) -> false, Map.of()), base)).isEmpty());
        var ring = new AgentDisplayFacts("0222110", 2);
        var second = new AgentDisplayFacts("0222110", 2);
        check(ring.immediate(Kind.LOST) && !ring.immediate(Kind.RESERVED));
        var a1 = new Event("live", "a");
        var b1 = new Event("error", "a");
        var c = new Event("live", "c");
        ring.offer(a1);
        ring.offer(b1);
        ring.offer(c);
        check(List.copyOf(ring.take()).equals(List.of(b1, c)));
        check(second.take().isEmpty());
        var live = new AgentDisplayWindowEpoch(3);
        live.updateMessages(Map.of(4, a1), second);
        live.updateMessages(Map.of(4, a1), second);
        live.updateMessages(Map.of(4, b1), second);
        check(List.copyOf(second.take()).equals(List.of(a1, b1)));
        live.updateMessages(Map.of(4, b1), second);
        live.updateMessages(Map.of(), second);
        live.updateMessages(Map.of(4, b1), second);
        live.retire();
        live.updateMessages(Map.of(4, c), second);
        check(List.copyOf(second.take()).equals(List.of(b1)));
        System.out.println("Classification, bounded events, deduplication and retirement passed");
    }
}
