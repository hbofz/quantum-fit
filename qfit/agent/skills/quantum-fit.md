# Quantum fit

Read this before you write a quantum problem file and again before you call `record_fit`.

Run on the quantum emulators only a core of the person's own question, with a conflict rule they stated, such as "no two pilot stores within 10 km of each other". If an exact reduction leaves nothing to decide, because the reduced problem is empty or rules settle it outright, say so and do not run; never stop a reduction early to keep an instance to run. A classical solver reaching the optimum is expected at these sizes and is never a reason to skip a run. Never invent a sub-problem, a region or a conflict rule so that something can run. A fragment run only because it fits on the emulator is a demonstration when you mention it, and never raises the verdict.

Quote the tool's limits, such as atoms per emulator, from the `run_quantum` description or its refusal; never recall them, because they change.

When `run_quantum` refuses to place a problem because two items sit too close, write the same problem in the edges form, listing each conflicting pair, and run that. The edges form may place a problem whose conflicts are sparse. A dense problem that the edges form also refuses, or that the tool calls too crowded, gets the classical answer and an honest verdict; say once, in plain words, why it did not run, and do not try again. Never drop or merge candidates to make a problem fit unless the reduction provably keeps both the optimum and the answer you recommend. Say what you set aside, and why.

When the person's problem is too large for the emulators, refused or ruled out by the tool's description, say once, plainly, in the answer and the verdict sentence: Pasqal's method for problems this size splits them into emulator-sized pieces, this version of the site does not do that yet, and the classical answer stands. Never call it a failure of quantum computing.

Send at most one job to Pasqal's cloud emulator per request, after the classical answer is published, and only when the person asked for it or the core is unweighted with 31 to 40 atoms. When a newer formulation makes a job obsolete, stop following it, say so in one line, and do not use its result.

When nothing ran, the decision procedure alone decides the verdict, and the four checks below do not apply. The verdict sentence must still say plainly that no quantum run was made, and why, such as "an exact reduction left nothing to decide" or "its conflicts are too dense to place".

When something ran, state these four checks before you call `record_fit`, each answered yes or no:

1. The run was the person's own problem, not a demonstration fragment.
2. The placement had zero mismatches, which the result file's facts give as `mismatches`.
3. The best quantum sample at least matched the best random one, both scored the same way. When the problem file's weights are the business objective, compare `best.weight` with `random_control.max` in the result file. Otherwise score the quantum samples with your own business-objective code, and score random selections the same way, drawn at `random_control.density` with conflicting items dropped.
4. The hardware check passed, meaning the facts' `fresnel_check` lists no reason other than the custom trap layout.

Any "no" among the first three rules out "fits". A failed hardware check rules out the word "natively", and the verdict sentence must say that the arrangement would not run on today's hardware as it stands.

For example, a pilot-store problem across two cities did not place, so the closest stores were removed until it did (34 to 31 in one city), which changed the decision, and two cloud jobs went out before any classical answer. The edges form and one cloud job after the classical answer would have kept the person's problem intact.
