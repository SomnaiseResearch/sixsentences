"use client";

import { useExtensionAccount } from "@/extensions/account";

import { isSampleOperator } from "../../../extensions/sample/account";

/** An operator page the sample overlay adds; it shows its tools only to accounts the API marks as operators. */
export default function SampleOperatorPage() {
  const operator = isSampleOperator(useExtensionAccount());

  return (
    <section className="mx-auto w-full max-w-xl space-y-4 p-8">
      <h1 className="font-display text-2xl">Sample operator console</h1>
      <p data-sample="operator">
        {operator ? "Operator tools are available." : "This page is only available to operators of this deployment."}
      </p>
    </section>
  );
}
