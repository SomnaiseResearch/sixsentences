"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import type { SettingsTab } from "@/components/settings/settings-dialog";
import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { ExtensionIcon } from "@/extensions/components";
import { extensionText, navItems } from "@/extensions/registry";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";

type OpenSettings = (tab?: SettingsTab) => void;

function isCurrent(pathname: string, href: string | undefined): boolean {
  if (href === undefined) return false;
  const path = href.split(/[?#]/, 1)[0];
  return pathname === path || pathname.startsWith(`${path}/`);
}

/**
 * Sidebar destinations contributed by extensions, styled like the workspace
 * destinations; an entry with a settings tab opens the settings dialog there.
 */
export function SidebarExtensionLinks({
  onNavigate,
  onOpenSettings,
}: {
  onNavigate: () => void;
  onOpenSettings: OpenSettings;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const { me } = useAuth();

  return navItems("sidebar", me).map((item) => (
    <div key={item.id} className="px-3 pb-1">
      <button
        type="button"
        onClick={() => {
          if (item.settingsTab !== undefined) {
            onOpenSettings(item.settingsTab);
            return;
          }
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

/** User-menu entries contributed by extensions; an entry with a settings tab opens the settings dialog there. */
export function UserMenuExtensionLinks({ onOpenSettings }: { onOpenSettings: OpenSettings }) {
  const { me } = useAuth();

  return navItems("user-menu", me).map((item) => {
    const content = (
      <>
        <ExtensionIcon icon={item.icon} contribution={item.id} className="size-4" />
        {extensionText(item.label, me?.language)}
      </>
    );
    if (item.settingsTab !== undefined) {
      const tab = item.settingsTab;
      return (
        <DropdownMenuItem key={item.id} onSelect={() => onOpenSettings(tab)}>
          {content}
        </DropdownMenuItem>
      );
    }
    return (
      <DropdownMenuItem key={item.id} asChild>
        <Link href={item.href}>{content}</Link>
      </DropdownMenuItem>
    );
  });
}
