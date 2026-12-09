// Runs a core job from a screen: tracks which action is busy, its progress line, and the problem if it fails.
import { ref } from "vue";
import { type Job, waitForJob } from "./events";
import { problemMessage } from "./queries";

export type Problem = {
  code?: string;
  title: string;
  detail?: string | null;
  fix?: { action: string; label: string } | null;
  data?: Record<string, unknown> | null;
};

export function asProblem(error: unknown, fallback: string): Problem {
  if (error && typeof error === "object" && "title" in error) return error as Problem;
  return { title: problemMessage(error, fallback) };
}

type Started = { data?: Job; error?: unknown };

export function useJobRunner<K extends string>() {
  const busy = ref<K | null>(null);
  const progress = ref("");
  const fraction = ref(0);
  const problem = ref<Problem | null>(null);

  /** Start a job and wait for it. Returns the finished job, or null when it could not start or failed. */
  async function run(kind: K, start: () => Promise<Started>, fallback: string): Promise<Job | null> {
    problem.value = null;
    busy.value = kind;
    progress.value = "";
    fraction.value = 0;
    try {
      const { data, error } = await start();
      if (error || !data) {
        problem.value = asProblem(error, fallback);
        return null;
      }
      const job = await waitForJob(data.id, (j) => {
        progress.value = j.message ?? progress.value;
        fraction.value = j.progress;
      });
      if (job.state !== "done") {
        problem.value = { code: job.error_code ?? undefined, title: job.error ?? fallback, data: job.error_data };
        return null;
      }
      return job;
    } catch (e) {
      problem.value = asProblem(e, fallback);
      return null;
    } finally {
      busy.value = null;
    }
  }

  return { busy, progress, fraction, problem, run };
}
