import {
  ArrowLeftRight,
  Bell,
  BrainCircuit,
  Boxes,
  LayoutDashboard,
  type LucideIcon,
  Package,
  PackagePlus,
  Settings,
  ShieldAlert,
  ShoppingCart,
  TrendingUp,
} from "lucide-react";

export interface NavItem {
  label: string;
  /** Route path. "/" is the index route. */
  path: string;
  icon: LucideIcon;
  description: string;
  /** Development phase that implements the module (CLAUDE.md section 11). */
  plannedPhase: string;
  ownerOnly?: boolean;
}

/** Primary navigation, in the order required by CLAUDE.md section 8 / SRS section 12. */
export const NAV_ITEMS: readonly NavItem[] = [
  {
    label: "Overview",
    path: "/",
    icon: LayoutDashboard,
    description: "Key inventory, sales, expiry and recommendation metrics for the store.",
    plannedPhase: "Phase 8",
  },
  {
    label: "POS Checkout",
    path: "/pos",
    icon: ShoppingCart,
    description: "Manual product search, cart, FEFO batch allocation and simulated payment.",
    plannedPhase: "Phase 4",
  },
  {
    label: "Products",
    path: "/products",
    icon: Package,
    description: "Product catalogue, categories, pricing and reorder thresholds.",
    plannedPhase: "Phase 2",
  },
  {
    label: "Inventory and Batches",
    path: "/inventory",
    icon: Boxes,
    description: "Batch-level stock, statuses and the inventory movement ledger.",
    plannedPhase: "Phase 3",
  },
  {
    label: "Goods Receiving",
    path: "/receiving",
    icon: PackagePlus,
    description: "Record incoming goods with batch numbers, quantities, costs and expiry dates.",
    plannedPhase: "Phase 3",
  },
  {
    label: "FreshGuard",
    path: "/freshguard",
    icon: ShieldAlert,
    description: "Expiry and wastage-risk monitoring using category warning windows.",
    plannedPhase: "Phase 5",
  },
  {
    label: "AI Insights",
    path: "/ai-insights",
    icon: BrainCircuit,
    description: "Demand forecasts, model evaluation and agent execution history.",
    plannedPhase: "Phases 6–7",
  },
  {
    label: "Replenishment Recommendations",
    path: "/replenishment",
    icon: TrendingUp,
    description: "Reorder points, safety stock and explainable reorder quantities.",
    plannedPhase: "Phase 7",
  },
  {
    label: "Alerts and Notifications",
    path: "/alerts",
    icon: Bell,
    description: "Low-stock, out-of-stock and expiry alerts with acknowledgement.",
    plannedPhase: "Phase 5",
  },
  {
    label: "Sales and Returns",
    path: "/sales",
    icon: ArrowLeftRight,
    description: "Completed sales, receipts and inspected returns.",
    plannedPhase: "Phase 4",
  },
  {
    label: "Settings",
    path: "/settings",
    icon: Settings,
    description: "Users, roles and store configuration such as expiry warning windows.",
    plannedPhase: "Phase 2",
    ownerOnly: true,
  },
];
