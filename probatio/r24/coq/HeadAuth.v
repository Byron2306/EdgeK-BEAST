From Coq Require Import List Bool NArith PeanoNat Lia.
Require Import Reach Propagate Binding Continuity Identity Fundamentum Admit.
Import ListNotations.
Open Scope nat_scope.

Record gen18_head := Gen18Head {
  gh_abi_version : nat;
  gh_quorum_ok : bool;
  gh_distinct_domains : nat;
  gh_vote_age_s : nat;
  gh_max_vote_age_s : nat;
  gh_now_ns : N;
  gh_expires_ns : N;
  gh_boot_id : N;
  gh_active_gen : nat;
  gh_seraph_non_expand : bool;
  gh_custodia_ok : bool;
  gh_nt03_lost : nat
}.

Definition gen18_head_valid (h : gen18_head) (host_boot : N) (host_gen : nat) : bool :=
  Nat.eqb (gh_abi_version h) 1 &&
  gh_quorum_ok h &&
  Nat.leb 2 (gh_distinct_domains h) &&
  Nat.leb (gh_vote_age_s h) (gh_max_vote_age_s h) &&
  N.ltb (gh_now_ns h) (gh_expires_ns h) &&
  N.eqb (gh_boot_id h) host_boot &&
  Nat.eqb (gh_active_gen h) host_gen &&
  Nat.ltb 0 (gh_active_gen h) &&
  gh_seraph_non_expand h &&
  gh_custodia_ok h &&
  Nat.eqb (gh_nt03_lost h) 0.

Record gen18_ticket := Gen18Ticket {
  gt_boot_id : N;
  gt_generation : nat;
  gt_stage : stage
}.

Definition gen18_permit (h : gen18_head) (host_boot : N) (host_gen : nat)
  (t : gen18_ticket) (z : sample) : bool :=
  gen18_head_valid h host_boot host_gen &&
  N.eqb (gt_boot_id t) host_boot &&
  Nat.eqb (gt_generation t) host_gen &&
  Admit.permit z (gt_stage t).

Theorem cross_reboot_snapshot_refused
  (h : gen18_head) (boot_old boot_new : N) (host_gen : nat)
  (t : gen18_ticket) (z : sample) :
  gt_boot_id t = boot_old ->
  boot_old <> boot_new ->
  gen18_permit h boot_new host_gen t z = false.
Proof.
  intros Ht Hneq. unfold gen18_permit.
  rewrite Ht.
  destruct (N.eqb_spec boot_old boot_new); [contradiction|].
  rewrite andb_false_r, andb_false_l. reflexivity.
Qed.

Theorem cross_reboot_withdrawal_refused
  (h : gen18_head) (host_boot : N) (host_gen : nat)
  (t : gen18_ticket) (z : sample) :
  Admit.scoped z = true ->
  (gt_stage t = Withdraw \/ gt_stage t = Restore \/ gt_stage t = Stale \/ gt_stage t = Missing) ->
  gen18_permit h host_boot host_gen t z = false.
Proof.
  intros Hsc Hst. unfold gen18_permit.
  destruct Hst as [H|[H|[H|H]]]; rewrite H.
  - destruct (Admit.withdrawal z Hsc) as [Hw _]. rewrite Hw, andb_false_r. reflexivity.
  - destruct (Admit.withdrawal z Hsc) as [_ [Hr _]]. rewrite Hr, andb_false_r. reflexivity.
  - destruct (Admit.withdrawal z Hsc) as [_ [_ [Hs _]]]. rewrite Hs, andb_false_r. reflexivity.
  - rewrite (Admit.missing z), andb_false_r. reflexivity.
Qed.

Theorem degraded_or_stale_head_refused
  (h : gen18_head) (host_boot : N) (host_gen : nat)
  (t : gen18_ticket) (z : sample) :
  (gh_distinct_domains h < 2 \/
   gh_max_vote_age_s h < gh_vote_age_s h \/
   N.le (gh_expires_ns h) (gh_now_ns h) \/
   gh_seraph_non_expand h = false \/
   gh_custodia_ok h = false \/
   gh_nt03_lost h <> 0) ->
  gen18_permit h host_boot host_gen t z = false.
Proof.
  intros Hbad. unfold gen18_permit, gen18_head_valid.
  destruct Hbad as [H|[H|[H|[H|[H|H]]]]].
  - destruct (Nat.leb_spec 2 (gh_distinct_domains h)); [lia|].
    repeat rewrite andb_false_r; repeat rewrite andb_false_l; reflexivity.
  - destruct (Nat.leb_spec (gh_vote_age_s h) (gh_max_vote_age_s h)); [lia|].
    repeat rewrite andb_false_r; repeat rewrite andb_false_l; reflexivity.
  - destruct (N.ltb_spec (gh_now_ns h) (gh_expires_ns h)); [lia|].
    repeat rewrite andb_false_r; repeat rewrite andb_false_l; reflexivity.
  - rewrite H. repeat rewrite andb_false_r; repeat rewrite andb_false_l; reflexivity.
  - rewrite H. repeat rewrite andb_false_r; repeat rewrite andb_false_l; reflexivity.
  - destruct (Nat.eqb_spec (gh_nt03_lost h) 0); [contradiction|].
    repeat rewrite andb_false_r; repeat rewrite andb_false_l; reflexivity.
Qed.

Theorem gen18_admit_implies_safe_byte
  (n : nat) (h : gen18_head) (host_boot : N) (host_gen : nat)
  (t : gen18_ticket) (z : sample) (i : nat) :
  test n z = true ->
  gen18_permit h host_boot host_gen t z = true ->
  In i (Admit.selected n z) ->
  Admit.safe_byte n (Admit.Req z i (gt_stage t)).
Proof.
  intros Htest Hperm Hsel.
  unfold gen18_permit in Hperm.
  repeat rewrite andb_true_iff in Hperm.
  destruct Hperm as [[[_ _] _] HAp].
  apply (Admit.admitted n z Htest (gt_stage t) i).
  unfold Admit.allowed. rewrite HAp. exact Hsel.
Qed.

Print Assumptions cross_reboot_snapshot_refused.
Print Assumptions cross_reboot_withdrawal_refused.
Print Assumptions degraded_or_stale_head_refused.
Print Assumptions gen18_admit_implies_safe_byte.
