"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { ApiError, apiRequest } from "@/lib/api";

/** A page the sample overlay adds; its buttons call the API through the shared client. */
export default function SamplePage() {
  const [outcome, setOutcome] = useState("");

  function call(path: string) {
    apiRequest(path, { method: "POST" })
      .then(() => setOutcome(`completed ${path}`))
      .catch((error: unknown) => {
        setOutcome(error instanceof ApiError ? `failed with ${error.status}` : "failed");
      });
  }

  return (
    <section className="mx-auto w-full max-w-xl space-y-4 p-8">
      <h1 className="font-display text-2xl">Sample extension page</h1>
      <div className="flex flex-wrap gap-2">
        <Button type="button" onClick={() => call("/sample/handled-limit")}>
          Trigger a handled limit
        </Button>
        <Button type="button" variant="outline" onClick={() => call("/sample/default-limit")}>
          Trigger a default limit
        </Button>
        <Button type="button" variant="outline" onClick={() => call("/sample/quota-limit")}>
          Trigger a claimed quota
        </Button>
      </div>
      <p data-sample="outcome">{outcome}</p>
    </section>
  );
}
