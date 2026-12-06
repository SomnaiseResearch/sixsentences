"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { ExtensionIcon } from "@/extensions/components";
import { extensionText, navItems } from "@/extensions/registry";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";

function isCurrent(pathname: string, href: string): boolean {
  const path = href.split(/[?#]/, 1)[0];
  return pathname === path || pathname.startsWith(`${path}/`);
}

/** Sidebar destinations contributed by extensions, styled like the workspace destinations. */
export function SidebarExtensionLinks({ onNavigate }: { onNavigate: () => void }) {
  const router = useRouter();
  const pathname = usePathname();
  const { me } = useAuth();

  return navItems("sidebar", me).map((item) => (
    <div key={item.id} className="px-3 pb-1">
      <button
        type="button"
        onClick={() => {
          onNavigate();
          router.push(item.href);
        }}
        className={cn(
          "flex h-9 w-full cursor-pointer items-center gap-2 rounded-full px-4 text-[0.8125rem] font-medium transition-colors",
          isCurrent(pathname, item.href)
            ? "bg-sidebar-accent text-sidebar-accent-foreground"
            : "text-sidebar-foreground/80 hover:bg-sidebar-accent hover:text-sidebar-foreground",
        )}
      >
        <ExtensionIcon icon={item.icon} contribution={item.id} className="size-4 text-moss" />
        {extensionText(item.label, me?.language)}
      </button>
    </div>
  ));
}

/** User-menu entries contributed by extensions. */
export function UserMenuExtensionLinks() {
  const { me } = useAuth();

  return navItems("user-menu", me).map((item) => (
    <DropdownMenuItem key={item.id} asChild>
      <Link href={item.href}>
        <ExtensionIcon icon={item.icon} contribution={item.id} className="size-4" />
        {extensionText(item.label, me?.language)}
      </Link>
    </DropdownMenuItem>
  ));
}
