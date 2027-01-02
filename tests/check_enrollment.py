"""Exercise the patched service against deterministic WMS, clock and pipe doubles."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

display = Path(sys.argv[1]) / 'services/core/java/com/android/server/display'
source = (display / 'AgentDisplayService.java').read_text()


def section(start, stop):
    i = source.index(start)
    return source[i:source.index(stop, i)]


methods = ''.join([
    section('    public void toast(', '    void displayChanged('),
    section('    private static void publishFacts(', '    private record Payload('),
    section('    private void updateWindows(', '    private static void sourceOverflow('),
    section('    private static void watchResult(', '    private static void factFields('),
    section('    public void widget(', '    private static ThreadPoolExecutor shellPool('),
    section('    private static void stopSession(', '    private static boolean supported('),
    section('    private static boolean supported(', '    private static String watchWindow('),
    # Substitute WMS and pixel capture only. Keep admission, cleanup and delivery.
    section('    private Delivery produce(', '            final long renderRequestedNs ='),
    """            final var windows = session.windows;
            session.ids.add(request);
            draw(session, windows, deadline, lease);
            return new Delivery(new JSONObject().put("requestId", request), new byte[]{1});
""",
    section('        } catch (Exception e) {\n            synchronized (session) {\n                session.lastError',
            '    private Capture capture('),
    section('    private static void markDelivery(', '    private static boolean disconnected('),
    section('    private void subscribe(', '    private record InputAction'),
    Path(__file__).with_name('SubscriptionCheck.in').read_text(),
    section('    private static long deadline(', '    private static void write(Session'),
])
# Observe waits under the real monitor without relying on timing or clock calls.
methods = methods.replace('session.wait(deadline.left("enrollment"))',
                          'events.add("check"); session.wait(deadline.left("enrollment"))')
methods = methods.replace('session.wait(Math.max(1, Math.min(STREAM_POLL_MS,',
                          'events.add("idle"); session.wait(Math.max(1, Math.min(STREAM_POLL_MS,')
view = Path(sys.argv[1]) / 'core/java/android/view/AgentDisplayViewPolicy.java'
policy = view.read_text()
methods += policy[policy.index('    static class Completion {'):policy.rindex('}')]
template = Path(__file__).with_name('EnrollmentCheck.in').read_text()
# Run the same behavioral assertion on the pre-barrier signature as well.
args = 's, targets, budget' if 'List<AgentWindow> windows, Budget deadline) throws' in methods else (
    's, targets, budget, lease')
host = template.replace('// SERVICE', methods).replace('DRAW_ARGS', args)
jdk = Path(os.environ['JAVA_HOME']) / 'bin'
with tempfile.TemporaryDirectory() as directory:
    file = Path(directory) / 'EnrollmentCheck.java'
    file.write_text(host)
    classes = [display / f'AgentDisplay{name}.java'
               for name in ('WindowEpoch', 'Demand', 'Phase', 'Options', 'Facts')]
    subprocess.run([jdk / 'javac', '-d', directory, *classes, file], check=True)
    subprocess.run([jdk / 'java', '-ea', '-cp', directory,
                    'com.android.server.display.EnrollmentCheck'], check=True, timeout=25)
