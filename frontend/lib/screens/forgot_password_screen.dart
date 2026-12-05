import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../core/app_state.dart';
import '../core/validators.dart';
import '../theme.dart';
import '../widgets/common.dart';
import 'auth_screen.dart';

/// Email -> code from the email -> new password.
class ForgotPasswordScreen extends StatefulWidget {
  const ForgotPasswordScreen({super.key});

  @override
  State<ForgotPasswordScreen> createState() => _ForgotPasswordScreenState();
}

class _ForgotPasswordScreenState extends State<ForgotPasswordScreen> {
  final _form = GlobalKey<FormState>();
  final _email = TextEditingController();
  final _code = TextEditingController();
  final _password = TextEditingController();
  final _confirm = TextEditingController();
  bool _codeSent = false;
  bool _busy = false;
  bool _hide = true;

  @override
  void dispose() {
    for (final c in [_email, _code, _password, _confirm]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _run(Future<void> Function() action) async {
    if (!_form.currentState!.validate()) return;
    setState(() => _busy = true);
    try {
      await action();
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).hideCurrentSnackBar();
      showError(context, e);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _send() => _run(() async {
        await context.read<AppState>().api.forgotPassword(_email.text.trim());
        if (!mounted) return;
        setState(() => _codeSent = true);
        ScaffoldMessenger.of(context)
          ..hideCurrentSnackBar()
          ..showSnackBar(const SnackBar(content: Text('Code sent')));
      });

  Future<void> _reset() => _run(() async {
        await context.read<AppState>().api.resetPassword(_email.text.trim(), _code.text.trim(), _password.text);
        if (!mounted) return;
        ScaffoldMessenger.of(context)
          ..hideCurrentSnackBar()
          ..showSnackBar(const SnackBar(content: Text('Password updated')));
        Navigator.of(context).pop();
      });

  @override
  Widget build(BuildContext context) {
    final eye = IconButton(
      icon: Icon(_hide ? Icons.visibility_outlined : Icons.visibility_off_outlined),
      onPressed: () => setState(() => _hide = !_hide),
    );
    return AuthFrame(
      leading: IconButton(
        tooltip: 'Back',
        icon: const Icon(Icons.arrow_back, color: Colors.white),
        onPressed: () => Navigator.of(context).pop(),
      ),
      child: Form(
        key: _form,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text('Reset password', style: display(28)),
            const SizedBox(height: 20),
            TextFormField(
              controller: _email,
              enabled: !_codeSent,
              keyboardType: TextInputType.emailAddress,
              decoration: fieldStyle('Email', icon: Icons.mail_outline),
              validator: (v) => (v ?? '').trim().contains('@') ? null : 'Enter a valid email',
              onFieldSubmitted: (_) => _codeSent ? null : _send(),
            ),
            if (_codeSent) ...[
              const SizedBox(height: 12),
              TextFormField(
                key: const Key('code'),
                controller: _code,
                keyboardType: TextInputType.number,
                maxLength: 6,
                inputFormatters: [FilteringTextInputFormatter.digitsOnly],
                decoration: fieldStyle('Code', icon: Icons.pin_outlined).copyWith(counterText: ''),
                validator: (v) => (v ?? '').length == 6 ? null : 'Enter the 6-digit code',
              ),
              const SizedBox(height: 12),
              TextFormField(
                key: const Key('new_password'),
                controller: _password,
                obscureText: _hide,
                decoration: fieldStyle('New password', icon: Icons.lock_outline).copyWith(suffixIcon: eye),
                validator: passwordProblem,
              ),
              const SizedBox(height: 12),
              TextFormField(
                key: const Key('confirm_password'),
                controller: _confirm,
                obscureText: _hide,
                decoration: fieldStyle('Confirm password', icon: Icons.lock_outline),
                validator: (v) => v == _password.text ? null : 'Passwords do not match',
                onFieldSubmitted: (_) => _reset(),
              ),
            ],
            const SizedBox(height: 20),
            FilledButton(
              onPressed: _busy ? null : (_codeSent ? _reset : _send),
              child: _busy
                  ? const SizedBox(
                      width: 22,
                      height: 22,
                      child: CircularProgressIndicator(strokeWidth: 2.4, color: Palette.onPrimary),
                    )
                  : Text(_codeSent ? 'Save password' : 'Send code'),
            ),
            if (_codeSent) ...[
              const SizedBox(height: 8),
              TextButton(
                onPressed: _busy ? null : () => setState(() => _codeSent = false),
                child: const Text('Resend code'),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
