import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const site = {
  plans: [{ id: "free", name: "Free", price_cents: 0, interval: "month", trial_days: 0, features: ["Delayed signals"], signal_delay_s: 60,
            stripe_price_id: null, active: true, position: 0 },
          { id: "pro", name: "Pro", price_cents: 1900, interval: "month", trial_days: 7, features: ["Real-time"], signal_delay_s: 0,
            stripe_price_id: "price_1", active: true, position: 1 }],
  keys: [{ name: "STRIPE_SECRET_KEY", label: "Stripe secret key", what: "Charges members.", set: true, mode: "test",
           get_it: "https://dashboard.stripe.com/apikeys", edit_url: "https://github.com/o/r/settings/secrets/actions/STRIPE_SECRET_KEY", new_url: "x" },
         { name: "ANTHROPIC_API_KEY", label: "AI API key (Anthropic)", what: "AI helpers.", set: false, mode: null,
           get_it: "https://console.anthropic.com", edit_url: "y", new_url: "https://github.com/o/r/settings/secrets/actions/new" }],
  warnings: ["Stripe is connected but the webhook secret is missing."], repo: "o/r", deployed_commit: "abc1234def567", can_apply: false,
  rule: "Keys are changed in GitHub secrets and loaded by Apply.",
};
const settings = { settings: { paid_plans_enabled: false, ai_monthly_cap_usd: "20", ai_model_routine: "m1", ai_model_deep: "m2" } };

vi.mock("../src/lib/api", async (orig) => ({
  ...(await orig<typeof import("../src/lib/api")>()),
  get: vi.fn((p: string) => Promise.resolve(p.startsWith("/api/admin/site") ? site : settings)),
}));

describe("owner site settings", () => {
  it("shows key status and links but never a key, plans to edit, and switches", async () => {
    const { default: OwnerPage, planFromForm } = await import("../src/pages/Owner");
    const { container } = render(<MemoryRouter><OwnerPage /></MemoryRouter>);
    await waitFor(() => expect(screen.getByText("Stripe secret key")).toBeTruthy());
    expect(screen.getByText("SET")).toBeTruthy();
    expect(screen.getByText("MISSING")).toBeTruthy();
    expect(screen.getByText("Change in GitHub").getAttribute("href")).toContain("/settings/secrets/actions/STRIPE_SECRET_KEY");
    expect(screen.getByText("Add in GitHub").getAttribute("href")).toContain("/settings/secrets/actions/new");
    expect(screen.getByText(/webhook secret is missing/)).toBeTruthy();
    expect((screen.getByText("Apply keys") as HTMLButtonElement).disabled).toBe(true);     // no GitHub token
    expect(container.querySelectorAll("input[type=password]").length).toBe(0);            // nowhere to paste a key
    expect(screen.getAllByDisplayValue("19.00").length).toBe(1);
    await waitFor(() => expect(screen.getByText(/Paid plans on/)).toBeTruthy());
    expect(planFromForm({ id: " Pro ", name: "Pro", price: "24.5", interval: "year", trial: "3", delay: "0",
                          features: "a\n\n b ", active: true, position: "2", stripe_price_id: null }))
      .toMatchObject({ id: "pro", price_cents: 2450, interval: "year", trial_days: 3, features: ["a", "b"], position: 2 });
  });
});
