/- Lean 4.22.0, core only. Time is measured in integral ticks from
   the first ready arrival. This is a model of the eligible workers,
   with no claim that a particular implementation meets its premises. -/
namespace Dispatch

-- One non-returning call per eligible worker until at least (release w).
-- Any choice of worker is allowed, including a thief. A handoff to
-- another eligible stack changes the set of workers in this premise.
theorem fixed_pool {n hold : Nat} {release : Fin n → Nat}
    (occupied : ∀ w, hold ≤ release w)
    (start : Nat) (eligible : ∃ w, release w ≤ start) :
    hold ≤ start := by
  obtain ⟨w, h⟩ := eligible
  exact Nat.le_trans (occupied w) h

-- All 10 workers are eligible for one ready item. With 3 using CPU,
-- the other 7 may be waiting inside polls or free to take work.
-- A decision from CPU count alone cannot identify the full pool.
theorem cpu_alone_insufficient :
    ¬ ∃ full : Nat → Prop, ∀ busy blocked : Nat, busy + blocked ≤ 10 →
        (full busy ↔ busy + blocked = 10) := by
  rintro ⟨full, policy⟩
  have occupied := (policy 3 7 (by decide)).mpr (by decide)
  have free := (policy 3 0 (by decide)).mp occupied
  contradiction

-- Count requests whose elapsed time from the intended arrival is ≥ limit.
def slow (gap limit : Nat) (finish : Nat → Nat) : Nat → Nat
  | 0 => 0
  | i + 1 => slow gap limit finish i + if gap * i + limit ≤ finish i then 1 else 0

-- Nearest-rank p99.9 is at least 'limit' iff strictly more than 1/1000
-- of observations reach 'limit'. ceil(999 * n / 1000) is one-based.
theorem nearest_rank (n misses : Nat) (bound : misses ≤ n) :
    n - misses < (999 * n + 999) / 1000 ↔ n < 1000 * misses := by
  omega

theorem below_rank (gap limit jobs : Nat) (finish : Nat → Nat) :
    jobs - slow gap limit finish jobs < (999 * jobs + 999) / 1000 ↔
      jobs < 1000 * slow gap limit finish jobs := by
  apply nearest_rank
  induction jobs with
  | zero => simp [slow]
  | succ i ih =>
    rw [slow]
    split <;> omega

theorem slow_prefix {gap limit k : Nat} {finish : Nat → Nat}
    (late : ∀ i, i < k → gap * i + limit ≤ finish i)
    (n : Nat) : min n k ≤ slow gap limit finish n := by
  induction n with
  | zero => simp
  | succ i ih =>
    unfold slow
    by_cases h : i < k
    · rw [if_pos (late i h)]
      omega
    · omega

-- A whole sample can have a bad tail from only a short initial hold.
-- No distributional assumptions, FIFO rule, or deadline for later jobs.
theorem fixed_tail {n hold gap limit k jobs : Nat} {release : Fin n → Nat}
    (occupied : ∀ w, hold ≤ release w)
    (start finish : Nat → Nat)
    (eligible : ∀ i, i < k → ∃ w, release w ≤ start i)
    (ordered : ∀ i, i < k → start i ≤ finish i)
    (in_sample : k ≤ jobs) (span : gap * (k - 1) + limit ≤ hold)
    (enough : jobs < 1000 * k) :
    jobs < 1000 * slow gap limit finish jobs := by
  have late : ∀ i, i < k → gap * i + limit ≤ finish i := by
    intro i hi
    have step := Nat.mul_le_mul_left gap (show i ≤ k - 1 by omega)
    have waits := fixed_pool occupied (start i) (eligible i hi)
    have ends := ordered i hi
    omega
  have lower := slow_prefix late jobs
  omega

-- Times in microseconds. Even if the rest of the ten-second trace
-- is immediate, 11 requests (including arrival at 10 ms) suffice.
example {release : Fin 10 → Nat} (occupied : ∀ w, 20000 ≤ release w)
    (start finish : Nat → Nat)
    (eligible : ∀ i, i < 11 → ∃ w, release w ≤ start i)
    (ordered : ∀ i, i < 11 → start i ≤ finish i) :
    10000 - slow 1000 10000 finish 10000 < 9990 := by
  apply (below_rank 1000 10000 10000 finish).mpr
  exact fixed_tail occupied start finish eligible ordered (by decide) (by decide) (by decide)

-- Nonvacuous schedule: one worker runs the short jobs in FIFO order
-- after time 20000. Ten simultaneous incumbents may have used any
-- amount of CPU during their occupation.
def delayedStart (i : Nat) := max (1000 * i) (20000 + 100 * i)

example (i : Nat) : delayedStart i + 100 ≤ delayedStart (i + 1) := by
  unfold delayedStart
  omega

example : 10000 < 1000 * slow 1000 10000 (fun i => delayedStart i + 100) 10000 :=
  fixed_tail (n := 10) (hold := 20000) (k := 11) (release := fun _ => 20000)
    (fun _ => Nat.le_refl _) delayedStart _
    (fun i _ => ⟨0, by change 20000 ≤ delayedStart i; unfold delayedStart; omega⟩)
    (by intros; omega) (by decide) (by decide) (by decide)

-- An explicit alternative schedule on ONE additional available stack.
-- It starts empty when detected, sees every arrival, and serves this
-- independent stream in order. 'service' includes any OS dispatch gaps.
def reserve (delay gap service : Nat) : Nat → Nat
  | 0 => delay + service
  | i + 1 => max (gap * (i + 1)) (reserve delay gap service i) + service

theorem reserve_bound (delay gap service : Nat) (fits : service ≤ gap) (i : Nat) :
    reserve delay gap service i ≤ gap * i + (delay + service) := by
  induction i with
  | zero => simp [reserve]
  | succ i ih =>
    rw [reserve, Nat.mul_succ]
    omega

-- Actual completion may be earlier than the worst case on each turn.
theorem fifo_bound {delay gap service : Nat} {finish : Nat → Nat}
    (first : finish 0 ≤ delay + service)
    (step : ∀ i, finish (i + 1) ≤ max (gap * (i + 1)) (finish i) + service)
    (fits : service ≤ gap) (i : Nat) :
    finish i ≤ gap * i + (delay + service) := by
  apply Nat.le_trans _ (reserve_bound delay gap service fits i)
  induction i with
  | zero => exact first
  | succ i ih =>
    have hi := step i
    rw [reserve]
    omega

theorem reserve_tail {delay gap service limit : Nat}
    (fits : service ≤ gap) (fast : delay + service < limit) (jobs : Nat) :
    slow gap limit (reserve delay gap service) jobs = 0 := by
  induction jobs with
  | zero => rfl
  | succ i ih =>
    have bound := reserve_bound delay gap service fits i
    rw [slow, ih, if_neg (by omega)]

example : slow 1000 10000 (reserve 500 1000 100) 10000 = 0 :=
  reserve_tail (by decide) (by decide) _

-- Negative control. If each service takes longer than the arrival gap,
-- even immediate admission on a dedicated spare yields growing latency.
theorem overload (delay gap service i : Nat) :
    (i + 1) * service ≤ reserve delay gap service i := by
  induction i with
  | zero => simp [reserve]
  | succ i ih =>
    rw [reserve, Nat.succ_mul]
    omega

-- Immediate wakeup cannot fix a sustained service deficit
-- on that single reserve. Here every completion misses by at least
-- one more tick per arrival.
example (gap i : Nat) :
    gap * i + (i + 1) ≤ reserve 0 gap (gap + 1) i := by
  have h := overload 0 gap (gap + 1) i
  rw [Nat.mul_comm (i + 1), Nat.add_mul, Nat.mul_succ, Nat.one_mul] at h
  omega

#print axioms fixed_tail
#print axioms cpu_alone_insufficient
#print axioms nearest_rank
#print axioms below_rank
#print axioms fifo_bound
#print axioms reserve_tail
#print axioms overload

end Dispatch
