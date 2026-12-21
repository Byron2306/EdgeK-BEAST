From Coq Require Import List Bool NArith.
Require Import Reach Propagate Binding Continuity World Identity Concrete Fundamentum Admit.
Import ListNotations.
Open Scope nat_scope.

Definition plan q := map (allowed size q) joined.
Definition counts := map (fun q=>population size q joined)
 [Seed;Withdraw;Restore;Reissue;Stale;Missing].
Definition remaining : list (list nat) := [[3;5;8;11;12;13;15;16;17;20;21;22;23;28;29;30;31;35;36;40;42;48;50;51;52;53;54;55;57;58;61;64];[3;5;8;11;12;13;15;16;17;20;21;22;23;28;29;30;31;35;36;40;42;48;50;51;52;53;54;55;57;58;61;64];[3;5;6;8;10;11;12;13;16;20;23;29;30;31;32;35;36;39;40;42;45;48;49;50;51;52;57;62;63];[3;5;6;8;10;11;12;13;16;20;23;29;30;31;32;35;36;39;40;42;45;48;49;50;51;52;57;62;63];[];[];[];[];[];[];[];[];[];[];[];[20;21;24;25;28;30;32;34;37;38;40;41;44;45;46;47;48;51;52;53;54;56;58;60;61;62;63;64];[]].
Theorem historical_admission :
 complete size 13 froot path_main path_A path_B /\
 Forall (result size) joined /\
 (forall z, In z joined -> forall q i, In i (allowed size q z) ->
   safe_byte size (Req z i q)).
Proof.
 destruct identity_history as [H [_ [_ [J _]]]].
 split;[exact H|]. split;[exact J|].
 intros z Z. apply admitted. pose proof checked_rows as T.
 rewrite forallb_forall in T. now apply T.
Qed.
Theorem exact_transfers :
 plan Seed=expected_positions /\ plan Withdraw=remaining /\
 plan Restore=remaining /\ plan Reissue=expected_positions /\
 plan Stale=remaining /\ counts=[202;150;150;202;150;0].
Proof. repeat split; vm_compute; reflexivity. Qed.
Example denied_despite_equality :
 permit witness_sample Missing=false /\
 values (old witness_sample) 3=values (fresh witness_sample) 3.
Proof. split; [apply missing|vm_compute;reflexivity]. Qed.
Example bad_derivation : infer context (Assume 0) <> Some C.
Proof. discriminate. Qed.
Print Assumptions historical_admission.
Print Assumptions exact_transfers.
Print Assumptions denied_despite_equality.
