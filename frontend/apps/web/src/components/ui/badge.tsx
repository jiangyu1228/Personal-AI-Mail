import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center rounded-lg border px-2 py-0.5 text-xs font-medium transition-colors",
  {
    variants: {
      variant: {
        default:
          "border-primary/20 bg-primary/12 text-primary dark:border-primary/30 dark:bg-primary/20 dark:text-indigo-200",
        secondary:
          "border-transparent bg-secondary/80 text-secondary-foreground",
        success:
          "border-emerald-300/70 bg-emerald-50/85 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300",
        warning:
          "border-amber-300/80 bg-amber-50/90 text-amber-800 dark:border-amber-400/30 dark:bg-amber-500/15 dark:text-amber-300",
        destructive:
          "border-rose-300/80 bg-rose-50/90 text-rose-700 dark:border-rose-500/35 dark:bg-rose-500/15 dark:text-rose-300",
        outline: "border-border/70 bg-white/40 text-foreground dark:bg-white/5",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return (
    <div className={cn(badgeVariants({ variant }), className)} {...props} />
  );
}

export { Badge, badgeVariants };
