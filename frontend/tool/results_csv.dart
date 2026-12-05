// Turns `flutter test --machine` output into test_results/frontend_*.csv.
// Usage: flutter test --machine | dart run tool/results_csv.dart
import 'dart:convert';
import 'dart:io';

void main() async {
  final names = <int, String>{};
  final files = <int, String>{};
  final starts = <int, int>{};
  final suites = <int, String>{};
  final rows = <List<Object>>[];
  await for (final line in stdin.transform(utf8.decoder).transform(const LineSplitter())) {
    if (!line.startsWith('{')) continue;
    final e = jsonDecode(line) as Map<String, dynamic>;
    switch (e['type']) {
      case 'suite':
        suites[e['suite']['id']] = (e['suite']['path'] as String).split(RegExp(r'[\/]')).last.replaceAll('.dart', '');
      case 'testStart':
        final t = e['test'];
        if ((t['url'] ?? t['root_url']) == null && t['line'] == null) continue; // loading entries
        names[t['id']] = t['name'];
        files[t['id']] = suites[t['suiteID']] ?? '';
        starts[t['id']] = e['time'];
      case 'testDone':
        final id = e['testID'];
        if (!names.containsKey(id) || e['hidden'] == true) continue;
        final status = e['skipped'] == true ? 'skipped' : (e['result'] == 'success' ? 'passed' : 'failed');
        rows.add([names[id]!, files[id]!, status, ((e['time'] - starts[id]) / 1000).toStringAsFixed(3)]);
    }
  }
  final out = Directory('../test_results')..createSync(recursive: true);
  String csv(List<Object> r) => r.map((v) => '"${v.toString().replaceAll('"', '""')}"').join(',');
  final lines = ['test,module,status,duration_s', ...rows.map(csv), ''];
  File('${out.path}/frontend_results.csv').writeAsStringSync(lines.join('\n'));
  int count(String s) => rows.where((r) => r[2] == s).length;
  final total = rows.fold<double>(0, (a, r) => a + double.parse(r[3] as String));
  File('${out.path}/frontend_summary.csv').writeAsStringSync('run_at,total,passed,failed,skipped,duration_s\n'
      '${DateTime.now().toIso8601String().substring(0, 19)},${rows.length},${count('passed')},${count('failed')},${count('skipped')},${total.toStringAsFixed(2)}\n');
  stdout.writeln(
      '${rows.length} tests: ${count('passed')} passed, ${count('failed')} failed, ${count('skipped')} skipped');
  if (count('failed') > 0) exitCode = 1;
}
