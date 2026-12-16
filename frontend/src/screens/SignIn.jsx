import { ScanLine } from 'lucide-react';
import { useState } from 'react';
import { errorLines, signIn } from '@/api';
import { Button } from '@/components/ui/button';
import { Input, Label } from '@/components/ui/input';

export default function SignIn({ onSignedIn }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await signIn(username, password));
    } catch (err) {
      setError(errorLines(err).join(' '));
      setPassword('');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid h-full place-items-center overflow-auto p-4">
      <form onSubmit={submit} className="flex w-full max-w-sm flex-col gap-4 rounded-lg border border-border bg-surface p-6 shadow-sm">
        <div className="flex items-center gap-3">
          <div className="grid size-8 place-items-center rounded-md bg-primary text-primary-foreground">
            <ScanLine className="size-5" aria-hidden />
          </div>
          <h1 className="text-lg font-semibold text-foreground">Sign in</h1>
        </div>
        <Label>
          Username
          <Input name="username" autoComplete="username" autoFocus required value={username} onChange={(e) => setUsername(e.target.value)} />
        </Label>
        <Label>
          Password
          <Input type="password" name="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        </Label>
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
        <Button type="submit" variant="primary" disabled={busy}>
          {busy ? 'Signing in…' : 'Sign in'}
        </Button>
        <p className="text-xs text-foreground-secondary">Accounts are created by your administrator on the server.</p>
      </form>
    </main>
  );
}
