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
        check(equivalent(old, added, 10, 10));
        check(!equivalent(old, added, 50, 50));
        check(compare(old, old).isEmpty());
        check(compare(added, old).contains(Kind.LOST));
        var disabled = List.of(new Layer(1, 0, 0, base.touch(),
                Map.of(7, new Target(7, 0, 0, 0, 20, 20))));
        check(compare(old, disabled).contains(Kind.LOST));
        check(!equivalent(old, disabled, 10, 10));
        var shifted = List.of(new Layer(1, 0, 0, base.touch(),
                Map.of(7, new Target(7, 1, 0, 0, 11, 20))));
        check(compare(old, shifted).isEmpty() && !equivalent(old, shifted, 15, 10));
        var replaced = List.of(new Layer(2, 0, 0, base.touch(), base.targets()));
        check(!equivalent(old, replaced, 10, 10));
        check(compare(old, List.of(new Layer(1, 11, 0, base.touch(), base.targets()))).contains(Kind.MOVED));
        check(compare(old, List.of(new Layer(1, 9, 0, base.touch(), base.targets()))).isEmpty());
        var overlay = new Layer(2, 0, 0, (x,y) -> x < 30, Map.of());
        check(compare(old, List.of(overlay, base)).contains(Kind.BLOCKED));
        check(!equivalent(old, List.of(overlay, base), 10, 10));
        check(compare(old, List.of(new Layer(2, 0, 0, (x,y) -> false, Map.of()), base)).isEmpty());
        var ring = new AgentDisplayFacts("0222110", 2);
        var second = new AgentDisplayFacts("0222110", 2);
        check(ring.immediate(Kind.LOST) && !ring.immediate(Kind.MESSAGE));
        for (int i = 1; i <= 3; i++) ring.retain(i, 1, 7, "ACT", Kind.MESSAGE, "x");
        check(ring.watermark == 3 && ring.evicted == 1 && ring.history.getFirst().id() == 2);
        check(second.watermark == 0 && second.history.isEmpty());
        System.out.println("Fact classification, route equivalence and history isolation passed");
    }
}
