"""Compile actual ViewRoot request, gate, RT callback and Reply with host doubles."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def extract(text, start, stop):
    first = text.index(start)
    return text[first:text.index(stop, first)]


view = Path(sys.argv[1]) / 'core/java/android/view'
root = (view / 'ViewRootImpl.java').read_text()
state = (view / 'AgentDisplayViewState.java').read_text()
methods = extract(root, '    private void requestAgentViewState(', '        // For whatever reason we')
methods += '        return true;\n    }\n'
methods += extract(root, '    private void cancelAgentFrame(', '    private boolean mAgentStructureScheduled')
reply = extract(state, '    static final class Reply', '    static boolean hasExternalView')
host = Path(__file__).with_name('ViewRootCheck.in').read_text()
host = host.replace('// METHODS', methods).replace('// REPLY', reply)
# Include the original state declarations when running against a historical patch.
first = root.rindex('\n\n', 0, root.index('    private int mAgentWatchedDisplay')) + 2
fields = root[first:root.index('    private void cancelAgentFrame')]
host = host.replace('// FIELDS', fields)
jdk = Path(os.environ['JAVA_HOME']) / 'bin'
with tempfile.TemporaryDirectory() as folder:
    tmp = Path(folder)
    (tmp / 'Host.java').write_text(host)
    walk = state[state.index('    private enum Coverage'):state.rindex('}')]
    walk = walk.replace('android.widget.', '').replace('android.text.InputType.TYPE_NULL', '0')
    widget = Path(__file__).with_name('WidgetCheck.in').read_text()
    (tmp / 'WidgetCheck.java').write_text(widget.replace('// WALK', walk))
    (tmp / 'Trace.java').write_text('''package android.os;
public class Trace {
    public static final long TRACE_TAG_VIEW = 1;
    public static boolean enabled;
    public static boolean isTagEnabled(long tag) { return enabled; }
    public static void instant(long tag, String text) {}
    public static void traceBegin(long tag, String text) {}
    public static void traceEnd(long tag) {}
}''')
    (tmp / 'SystemClock.java').write_text('''package android.os;
public class SystemClock {
    public static long now;
    public static long uptimeMillis() { return now; }
    public static long elapsedRealtimeNanos() { return now * 1000000; }
}''')
    subprocess.run([jdk / 'javac', '-d', tmp, view / 'AgentDisplayViewPolicy.java',
                    *tmp.glob('*.java')], check=True)
    subprocess.run([jdk / 'java', '-ea', '-cp', tmp, 'android.view.Host'], check=True)
    subprocess.run([jdk / 'java', '-ea', '-cp', tmp, 'android.view.WidgetCheck'], check=True)
