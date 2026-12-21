import Lean

/- Media lifecycle specification. Byte verification, truthful usage, native tool
   execution and remote cancellation are assumptions outside this model. -/
namespace MediaJobs

-- queued, submitting, running, collecting, completed, cancel_requested,
-- cancelled, failed, submission_unknown
def allowed (source target : Nat) : Bool :=
  match source with
  | 0 => [1, 5, 7].contains target
  | 1 => [2, 3, 8, 5, 7].contains target
  | 2 => [3, 5, 7, 8].contains target
  | 3 => [4, 7, 5].contains target
  | 5 => [6, 3, 7, 8].contains target
  | _ => false

def fenced (current supplied : Nat) (live : Bool) : Bool :=
  current == supplied && live

def recover (state : Nat) (knownId : Bool) : String :=
  if state == 1 && !knownId then "submission_unknown" else "claim"

/-- A confirmed provider rejection may terminally repair an unknown submission.
    This is an administrative accounting repair, not an ordinary transition:
    the job never becomes claimable again and no provider result is invented. -/
def repair (state : Nat) : Bool → String
  | false => "none"
  | true => if state = 8 then "failed" else "none"

theorem repair_requires_evidence (state : Nat) : repair state false = "none" := rfl

theorem repair_only_from_unknown (state : Nat) (h : repair state true ≠ "none") : state = 8 := by
  by_cases h8 : state = 8
  · exact h8
  · have hnone : repair state true = "none" := by
      change (if state = 8 then "failed" else "none") = "none"
      rw [if_neg h8]
    exact absurd hnone h

theorem no_replay_after_unknown (target : Nat) : allowed 8 target = false := by
  simp [allowed]

theorem completion_terminal (target : Nat) : allowed 4 target = false := by
  simp [allowed]

theorem cancelled_terminal (target : Nat) : allowed 6 target = false := by
  simp [allowed]

theorem failed_terminal (target : Nat) : allowed 7 target = false := by
  simp [allowed]

theorem expired_worker_cannot_write (current supplied : Nat) :
    fenced current supplied false = false := by
  simp [fenced]

theorem stale_worker_cannot_write (current supplied : Nat) (h : current ≠ supplied) :
    fenced current supplied true = false := by
  simp [fenced, h]

theorem uncertain_submission_never_claimed : recover 1 false = "submission_unknown" := by
  decide

def names := ["queued", "submitting", "running", "collecting", "completed",
              "cancel_requested", "cancelled", "failed", "submission_unknown"]

def main (args : List String) : IO Unit := do
  match args with
  | [path] =>
    let transitions := (List.range 9).flatMap fun source =>
      (List.range 9).map fun target => Lean.Json.mkObj [
        ("source", Lean.toJson (names[source]!)), ("target", Lean.toJson (names[target]!)),
        ("allowed", Lean.toJson (allowed source target))]
    let fences := (List.range 3).flatMap fun current =>
      (List.range 3).flatMap fun supplied =>
      [false, true].map fun live => Lean.Json.mkObj [
        ("current", Lean.toJson current), ("supplied", Lean.toJson supplied),
        ("live", Lean.toJson live), ("allowed", Lean.toJson (fenced current supplied live))]
    let recovery := (List.range 9).flatMap fun state =>
      [false, true].map fun known => Lean.Json.mkObj [
        ("state", Lean.toJson (names[state]!)), ("known_id", Lean.toJson known),
        ("action", Lean.toJson (recover state known))]
    let repairs := (List.range 9).flatMap fun state =>
      [false, true].map fun confirmed => Lean.Json.mkObj [
        ("state", Lean.toJson (names[state]!)), ("confirmed", Lean.toJson confirmed),
        ("target", Lean.toJson (repair state confirmed))]
    IO.FS.writeFile ⟨path⟩ ((Lean.Json.mkObj [
      ("transitions", Lean.toJson transitions), ("fences", Lean.toJson fences),
      ("recovery", Lean.toJson recovery), ("repairs", Lean.toJson repairs)]).compress ++ "\n")
  | _ => throw <| IO.userError "usage: lean --run Model.lean cases.json"

end MediaJobs

def main := MediaJobs.main
