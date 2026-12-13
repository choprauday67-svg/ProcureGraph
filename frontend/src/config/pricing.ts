/**
 * Plans shown on the landing page. Edit freely: nothing else reads these numbers yet.
 * Limits are not enforced by the backend and there is no billing integration.
 */
export type Plan = {
  id: "free" | "pro";
  name: string;
  price: number; // INR per month
  blurb: string;
  features: string[];
  cta: string;
  note?: string;
  featured?: boolean;
};

export const PLANS: Plan[] = [
  {
    id: "free",
    name: "Free",
    price: 0,
    blurb: "Try the whole flow end to end, safely.",
    features: [
      "3 sourcing requests a month",
      "Up to 12 vendors found per request",
      "Sandbox mode: every RFQ lands in your own inbox",
      "Reads PDF, Excel, CSV, JSON and plain email quotes",
      "Landed-cost comparison and best-quote pick",
    ],
    cta: "Start free",
  },
  {
    id: "pro",
    name: "Pro",
    price: 1000,
    blurb: "For teams buying in bulk every month.",
    features: [
      "Unlimited sourcing requests",
      "Send RFQs to the vendors you approve",
      "Follow-up drafts for missing terms and questions",
      "Exception review for budget and deadline risks",
      "Full audit trail of every email and decision",
    ],
    cta: "Start with Free",
    note: "Billing opens soon. Start on Free and upgrade when it does.",
    featured: true,
  },
];
