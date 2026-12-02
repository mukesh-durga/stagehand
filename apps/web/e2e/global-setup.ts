import { initStateDir, resetInfra, startApi, startWeb, startWorker, stopAll } from "./stack";

/** Fresh isolated stack for the whole suite; the returned function tears it down. */
export default async function globalSetup(): Promise<() => Promise<void>> {
  initStateDir();
  resetInfra();
  await startApi();
  await startWorker("worker");
  await startWeb();
  return stopAll;
}
