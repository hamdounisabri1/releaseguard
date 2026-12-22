import {
  CheckCircle2,
  LayoutDashboard,
  type LucideIcon,
  Package,
  Rocket,
  ScrollText,
  Settings,
} from "lucide-react";

export type NavItem = {
  title: string;
  href: string;
  icon: LucideIcon;
};

/** Main sidebar navigation (routes from guide §5.6). The pages land sprint by sprint. */
export const mainNav: readonly NavItem[] = [
  { title: "Dashboard", href: "/dashboard", icon: LayoutDashboard },
  { title: "Applications", href: "/applications", icon: Package },
  { title: "Deployments", href: "/deployments", icon: Rocket },
  { title: "Approvals", href: "/approvals", icon: CheckCircle2 },
  { title: "Audit log", href: "/audit", icon: ScrollText },
  { title: "Settings", href: "/settings", icon: Settings },
];

/** True when `pathname` is `href` itself or a page below it. */
export function isActivePath(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function findNavItem(pathname: string): NavItem | undefined {
  return mainNav.find((item) => isActivePath(pathname, item.href));
}
