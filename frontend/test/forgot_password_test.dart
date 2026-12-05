import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qissago/core/app_state.dart';
import 'package:qissago/core/validators.dart';
import 'package:qissago/screens/auth_screen.dart';
import 'package:qissago/screens/forgot_password_screen.dart';
import 'package:qissago/theme.dart';
import 'package:qissago/widgets/media.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'helpers.dart';

Future<AppState> signedOut() async {
  SharedPreferences.setMockInitialValues({});
  final state = AppState(client: fakeBackend());
  await state.init();
  return state;
}

Future<void> openForgot(WidgetTester tester) async {
  setScreen(tester, 500, 1000);
  await tester.pumpWidget(appWith(await signedOut(), const AuthScreen()));
  await tester.pumpAndSettle();
  await tester.tap(find.text('Forgot password?'));
  await tester.pumpAndSettle();
}

Future<void> sendCode(WidgetTester tester) async {
  await tester.enterText(find.byType(TextFormField).first, 'ayesha@example.com');
  await tester.tap(find.text('Send code'));
  await tester.pumpAndSettle();
}

Future<void> fillReset(WidgetTester tester, String code, String pw, [String? confirm]) async {
  await tester.enterText(find.byKey(const Key('code')), code);
  await tester.enterText(find.byKey(const Key('new_password')), pw);
  await tester.enterText(find.byKey(const Key('confirm_password')), confirm ?? pw);
  await tester.tap(find.text('Save password'));
  await tester.pumpAndSettle();
}

void main() {
  setUp(() {
    googleFontsEnabled = false;
    videosEnabled = false;
  });

  testWidgets('login has a forgot password link that opens the reset screen', (tester) async {
    await openForgot(tester);
    expect(find.byType(ForgotPasswordScreen), findsOneWidget);
    expect(find.text('Send code'), findsOneWidget);
  });

  test('password rule matches the backend', () {
    expect(passwordProblem('Strong@123'), isNull);
    expect(passwordProblem('Sh@rt1'), 'At least 8 characters');
    expect(passwordProblem('lowercase@1'), 'Add an uppercase letter');
    expect(passwordProblem('UPPERCASE@1'), 'Add a lowercase letter');
    expect(passwordProblem('NoNumber@abc'), 'Add a number');
    expect(passwordProblem('NoSpecial123'), 'Add a special character');
  });

  testWidgets('sign up rejects a weak password', (tester) async {
    setScreen(tester, 500, 1000);
    await tester.pumpWidget(appWith(await signedOut(), const AuthScreen()));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Create an account'));
    await tester.pumpAndSettle();
    final fields = find.byType(TextFormField);
    await tester.enterText(fields.at(0), 'Ayesha');
    await tester.enterText(fields.at(1), 'ayesha@example.com');
    await tester.enterText(fields.at(2), 'weakpass');
    await tester.tap(find.text('Sign up'));
    await tester.pumpAndSettle();
    expect(find.text('Add an uppercase letter'), findsOneWidget);
  });

  testWidgets('forgot link is hidden on sign up', (tester) async {
    setScreen(tester, 500, 1000);
    await tester.pumpWidget(appWith(await signedOut(), const AuthScreen()));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Create an account'));
    await tester.pumpAndSettle();
    expect(find.text('Forgot password?'), findsNothing);
  });

  testWidgets('empty email is rejected', (tester) async {
    await openForgot(tester);
    await tester.tap(find.text('Send code'));
    await tester.pumpAndSettle();
    expect(find.text('Enter a valid email'), findsOneWidget);
    expect(find.byKey(const Key('code')), findsNothing);
  });

  testWidgets('code then new password returns to login', (tester) async {
    await openForgot(tester);
    await sendCode(tester);
    expect(find.byKey(const Key('code')), findsOneWidget);
    await fillReset(tester, '123456', 'NewPass@123');
    expect(find.byType(ForgotPasswordScreen), findsNothing);
    expect(find.text('Password updated'), findsOneWidget);
  });

  testWidgets('weak or mismatched passwords are rejected', (tester) async {
    await openForgot(tester);
    await sendCode(tester);
    await fillReset(tester, '123456', 'short');
    expect(find.text('At least 8 characters'), findsOneWidget);
    await fillReset(tester, '123456', 'lowercase@123');
    expect(find.text('Add an uppercase letter'), findsOneWidget);
    await fillReset(tester, '123456', 'NoSpecial123');
    expect(find.text('Add a special character'), findsOneWidget);
    await fillReset(tester, '123456', 'NewPass@123', 'NewPass@124');
    expect(find.text('Passwords do not match'), findsOneWidget);
  });

  testWidgets('wrong code shows the server message', (tester) async {
    await openForgot(tester);
    await sendCode(tester);
    await fillReset(tester, '999999', 'NewPass@123');
    expect(find.byType(ForgotPasswordScreen), findsOneWidget);
    expect(find.text('Invalid code'), findsOneWidget);
  });
}
