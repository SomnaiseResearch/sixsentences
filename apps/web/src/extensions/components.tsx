"use client";

/**
 * React mount points for extension contributions. Every extension component
 * renders inside an ExtensionBoundary, so one that fails disappears on its own
 * instead of taking the surrounding community UI down with it.
 */
import { usePathname } from "next/navigation";
import { Component, useEffect, type ComponentType, type ErrorInfo, type ReactNode } from "react";

import {
  overlayComponents,
  reportPageView,
  reportsPageViews,
  slotComponents,
  slotReplacement,
} from "@/extensions/registry";
import type {
  ExtensionIconComponent,
  ExtensionReplaceableSlotName,
  ExtensionReplacementProps,
  ExtensionSlotName,
  ExtensionSlotProps,
} from "@/extensions/types";
import { cn } from "@/lib/utils";

type ExtensionBoundaryProps = {
  contribution: string;
  fallback?: ReactNode;
  children: ReactNode;
};

/** Hides one failing extension component and logs why. */
export class ExtensionBoundary extends Component<ExtensionBoundaryProps, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(
      `The web extension contribution "${this.props.contribution}" failed and is hidden.`,
      error,
      info.componentStack,
    );
  }

  render(): ReactNode {
    return this.state.failed ? (this.props.fallback ?? null) : this.props.children;
  }
}

/**
 * Renders the components extensions contribute to one named place, or nothing;
 * the desktop client places pass their data on to the components.
 */
export function ExtensionSlot({ name, ...props }: { name: ExtensionSlotName } & ExtensionSlotProps) {
  return slotComponents(name).map(({ id, Component: Contribution }) => (
    <ExtensionBoundary key={id} contribution={id}>
      <Contribution {...props} />
    </ExtensionBoundary>
  ));
}

/**
 * Renders the community default of a replaceable slot, or the extension
 * component that replaces it; a failing replacement gives way to the default.
 * Without a replacement the default renders exactly as if there were no slot.
 */
export function ExtensionReplaceableSlot({
  name,
  fallback: Fallback,
  className,
  ...props
}: {
  name: ExtensionReplaceableSlotName;
  fallback: ComponentType<ExtensionReplacementProps>;
} & ExtensionReplacementProps) {
  const communityDefault = <Fallback className={className} {...props} />;
  const replacement = slotReplacement(name);
  if (!replacement) return communityDefault;
  const { id, Component: Replacement } = replacement;
  return (
    <ExtensionBoundary contribution={id} fallback={communityDefault}>
      <Replacement className={className} {...props} />
    </ExtensionBoundary>
  );
}

/** Mounts every extension overlay once in the signed-in workspace. */
export function ExtensionOverlays() {
  return overlayComponents().map(({ id, Component: Overlay }) => (
    <ExtensionBoundary key={id} contribution={id}>
      <Overlay />
    </ExtensionBoundary>
  ));
}

function PageViewReporter() {
  const pathname = usePathname();
  useEffect(() => {
    if (pathname) reportPageView(pathname);
  }, [pathname]);
  return null;
}

/** Reports workspace page views to extensions that record them; renders nothing without one. */
export function ExtensionPageViews() {
  return reportsPageViews ? <PageViewReporter /> : null;
}

/** Draws an extension icon, or keeps its space when there is none or it fails. */
export function ExtensionIcon({
  icon: Icon,
  contribution,
  className,
}: {
  icon?: ExtensionIconComponent;
  contribution: string;
  className?: string;
}) {
  const placeholder = <span aria-hidden="true" className={cn("inline-block shrink-0", className)} />;
  if (!Icon) return placeholder;
  return (
    <ExtensionBoundary contribution={contribution} fallback={placeholder}>
      <Icon className={className} />
    </ExtensionBoundary>
  );
}
