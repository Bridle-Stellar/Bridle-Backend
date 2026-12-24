# Vercel AI SDK HTTP Tool

The JSON descriptor at [`VERCEL_AI_SDK_TOOL.json`](VERCEL_AI_SDK_TOOL.json) describes the `bridle_prepare_payment` tool. It maps directly to `POST /relay/prepare`; it does not hold or accept signing keys.

Set only environment variables in the host application:

```bash
export BRIDLE_BASE_URL="http://localhost:8000"
export BRIDLE_API_KEY="replace-with-a-configured-bridle-api-key"
```

The API key must be an accepted key from `BRIDLE_API_KEYS` on the backend. Never put it in the descriptor or commit it.

## TypeScript

Use the AI SDK's `tool()` helper with Zod input validation:

```typescript
import { tool } from "ai";
import { z } from "zod";

const baseUrl = process.env.BRIDLE_BASE_URL ?? "http://localhost:8000";
const apiKey = process.env.BRIDLE_API_KEY;

if (!apiKey) {
  throw new Error("BRIDLE_API_KEY is required");
}

export const bridlePreparePayment = tool({
  description:
    "Prepare a guarded Stellar payment for signing. This endpoint returns unsigned Soroban authorization entries.",
  inputSchema: z.object({
    agent_public_key: z.string().describe("Registered agent Stellar address"),
    destination: z.string().describe("Destination Stellar address"),
    amount: z
      .string()
      .regex(/^[1-9][0-9]*$/, "Use a positive integer in the token's smallest unit"),
    token: z.string().describe('Use "native" or a SEP-41 token contract ID'),
    resource: z.string().optional(),
  }),
  execute: async (input) => {
    const response = await fetch(`${baseUrl}/relay/prepare`, {
      method: "POST",
      headers: {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-API-Key": apiKey,
      },
      body: JSON.stringify(input),
    });

    if (!response.ok) {
      const body = await response.text();
      throw new Error(`Bridle prepare failed (${response.status}): ${body}`);
    }

    return response.json();
  },
});
```

Register the tool with a model:

```typescript
import { generateText } from "ai";

const result = await generateText({
  model: modelProvider("model-name"),
  tools: {
    bridle_prepare_payment: bridlePreparePayment,
  },
  prompt: "Prepare a payment of 1000000 units from G_AGENT to G_DESTINATION using native.",
});
```

The tool prepares authorization entries only. Signing and calling `POST /relay/submit` are deliberately separate: the agent's private key must be handled by a trusted signer and must never be placed in the LLM prompt or this descriptor.
