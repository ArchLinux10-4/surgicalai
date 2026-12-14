/**
 * Rows for the "which model does what" tooltip next to Automatic fix rounds.
 *
 * The models come from backend/data/model_roles.json. healModelHelp.test.ts
 * fails if a model or role here drifts from that file, so update both together.
 */
export interface HealModelRow {
  job: string
  detail: string
  /** Model that runs the job. */
  model: string
  /** Model tried if `model` errors or returns nothing. */
  then?: string
  /** Key in model_roles.json (the "role" the backend looks the model up by). */
  role: string
}

export const HEAL_MODEL_ROWS: HealModelRow[] = [
  {
    job: 'QA reviewer',
    detail: 'The first review and every re-review',
    model: 'claude-sonnet-5-5',
    role: 'qa',
  },
  {
    job: 'Correction',
    detail: 'Writes the fix in each round',
    model: 'claude-sonnet-5-5',
    role: 'qa_correction',
  },
  {
    job: 'Second opinion',
    detail: 'Only when Grok wrote the edit',
    model: 'claude-sonnet-5-5',
    role: 'qa_second_opinion',
  },
  {
    job: 'Integration QA',
    detail: 'After multi-step tasks',
    model: 'claude-sonnet-5-5',
    role: 'qa_integration',
  },
  {
    job: 'Refusal fallback',
    detail: 'If Sonnet 5.5 declines to review',
    model: 'claude-sonnet-5',
    role: 'qa_refusal_fallback',
  },
  {
    job: 'Reviewer without a Claude key',
    detail: "If the Anthropic client can't be created",
    model: 'gpt-5.6-terra',
    then: 'gpt-4.1',
    role: 'qa_openai_fallback',
  },
  {
    job: 'Correction without a Claude key',
    detail: 'Writes the fix for OpenAI-only users (Grok users keep their Grok model)',
    model: 'gpt-5.6-terra',
    role: 'qa_correction_openai',
  },
]

/** model_roles.json key that holds the `then` model for a row, when it has one. */
export const FAILBACK_ROLE = 'qa_openai_failback'
