import type { ReactNode } from "react";
import { Link, useParams } from "react-router-dom";

const UPDATED = "2026-11-02";

const PAGES: Record<string, { title: string; body: ReactNode }> = {
  terms: {
    title: "Terms of use",
    body: (
      <>
        <p>PolyCracker is a private research dashboard for Polymarket US crypto Up/Down markets, run by its owner, Captain Polly. By using it you agree to these terms.</p>
        <h2>Who can use it</h2>
        <p>You must be 18 or older and allowed to view prediction-market research where you live. Access is by invite; the owner can remove access at any time.</p>
        <h2>What PolyCracker is — and isn't</h2>
        <ul>
          <li>It shows model estimates, signals and the results of the owner's own bot. It is <strong>not financial, investment or trading advice</strong>, and nothing here is a recommendation to buy or sell.</li>
          <li>PolyCracker never holds, moves or trades members' money. If you trade, you do it yourself, on your own account, at your own risk.</li>
          <li>PolyCracker is not affiliated with, endorsed by or operated by Polymarket.</li>
        </ul>
        <h2>Your conduct</h2>
        <ul>
          <li>No scams, phishing links, wallet "drainers", requests for seed phrases or private keys, impersonation, spam, harassment or illegal content. Breaking this gets you removed.</li>
          <li>Don't share your account or try to get around access controls, rate limits or the Free-plan delay.</li>
          <li>Don't copy the dashboard's data to resell it.</li>
        </ul>
        <h2>No guarantees</h2>
        <p>Data can be late, wrong or missing. Signals can and do lose. Past results — backtest, paper or live — don't predict future results. The service is provided "as is", without warranties, and the owner isn't liable for losses from using it, to the fullest extent the law allows.</p>
        <h2>Paid plans</h2>
        <p>If paid plans are offered, prices and what they include are shown on the Plans page before you pay. You can cancel any time from the billing portal; access continues until the end of the paid period.</p>
        <h2>Changes</h2>
        <p>These terms may change; the date at the top shows the latest version. Continuing to use PolyCracker means you accept the update.</p>
      </>
    ),
  },
  privacy: {
    title: "Privacy policy",
    body: (
      <>
        <p>PolyCracker collects only what it needs to run accounts, keep them secure and run the chat.</p>
        <h2>What we store</h2>
        <ul>
          <li><strong>Account:</strong> email, display name, a one-way password hash (Argon2), your 2FA and passkey public data, role and plan.</li>
          <li><strong>Security:</strong> sign-in times, IP addresses and browser type for your sessions and for failed sign-in attempts (to stop attacks).</li>
          <li><strong>Chat:</strong> your messages, reactions and images you upload. Moderators can see reports and moderation actions.</li>
          <li><strong>Billing (only if paid plans are on):</strong> handled by Stripe; PolyCracker stores your Stripe customer ID and plan, never your card number.</li>
        </ul>
        <h2>What we don't do</h2>
        <ul>
          <li>No advertising trackers or third-party analytics. The only cookie is your sign-in session.</li>
          <li>We never sell your data. Log files redact passwords, tokens and keys automatically.</li>
        </ul>
        <h2>Your choices</h2>
        <p>You can sign out of every device from Account → Security. To delete your account and chat history, ask the owner in chat or by email; it's removed within 30 days, except records we must keep for security or legal reasons.</p>
        <h2>Where data lives</h2>
        <p>On a private server in the United States (AWS), with encrypted disks and encrypted daily backups kept for 14 days.</p>
      </>
    ),
  },
  disclaimer: {
    title: "Risk disclaimer",
    body: (
      <>
        <p><strong>Trading prediction markets can lose all the money you put in.</strong> Short-window crypto markets move fast, and even a "LOCKED" call can be wrong.</p>
        <ul>
          <li>Every win rate, P&amp;L and edge on PolyCracker shows its sample size, a 95% confidence interval, and whether it comes from a backtest, paper trading or live trading. Small samples are noisy; treat them with caution.</li>
          <li>Backtests and paper trading include estimated fees and slippage, but real fills can be worse.</li>
          <li>The owner's bot trades its own dedicated account only. Its results are not a promise of yours.</li>
          <li>Only trade on venues and accounts you're legally allowed to use. Don't use VPNs or other tricks to get around restrictions.</li>
        </ul>
        <p>Nothing on PolyCracker is financial advice.</p>
      </>
    ),
  },
};

export function Legal() {
  const { page = "terms" } = useParams();
  const p = PAGES[page] ?? PAGES.terms;
  return (
    <div className="mx-auto max-w-2xl px-4 py-10">
      <Link to="/grid" className="text-sm text-info">← Back to PolyCracker</Link>
      <article className="legal mt-4 space-y-3 text-sm leading-relaxed">
        <h1 className="text-xl font-semibold">{p.title}</h1>
        <p className="text-xs text-muted">Last updated {UPDATED}. Plain-English template — have a lawyer review it before charging for access.</p>
        {p.body}
      </article>
      <nav className="mt-8 flex gap-4 text-xs text-muted">
        {Object.entries(PAGES).map(([k, v]) => <Link key={k} className="underline" to={`/legal/${k}`}>{v.title}</Link>)}
      </nav>
    </div>
  );
}
