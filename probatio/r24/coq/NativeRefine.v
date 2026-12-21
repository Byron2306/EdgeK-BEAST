From Coq Require Import List Bool NArith ZArith PeanoNat Arith.Wf_nat Lia.
Require Import Reach Crystal Geometry Bound Propagate Binding Continuity Identity Fundamentum Admit.
Import ListNotations.
Open Scope Z_scope.

(* Concrete C-machine model of graph.c (R19 / BEAST native graph engine).
   Captures signed int sentinels (-1 for None, 0..255 for valid Byte),
   parent index bounds (p < 0 for None, 0 <= p < i for valid DAG edge),
   3-slot input boundary (i < 3), 512-byte split lookup table, and
   observable output buffer values[0..n-1]. *)

Record c_node := CNode {
  cp0 : Z;
  cp1 : Z;
  con : bool;
  cval : Z;
  cdirty : bool
}.

Record c_graph := CGraph {
  cn : nat;
  cmode : Z;
  cinputs : nat -> Z;
  ctable : list N;
  cnodes : nat -> c_node
}.

Definition byte_z (v : Z) : Prop := 0 <= v /\ v < 256.

(* Abstraction relation between C signed int sentinel and Coq option N *)
Definition R_val (z : Z) (o : option N) : Prop :=
  match o with
  | None => z = -1
  | Some x => byte_z z /\ Z.to_N z = x
  end.

Definition c_opt_parent (p : Z) : option nat :=
  if p <? 0 then None else Some (Z.to_nat p).

Definition abs_node (cg : c_graph) (i : nat) : node :=
  let q := cnodes cg i in
  if Nat.ltb i 3 then
    Input (con q) (Z.to_N (cinputs cg i))
  else
    Gate (con q) (c_opt_parent (cp0 q)) (c_opt_parent (cp1 q)).

Definition abs_val (z : Z) : option N :=
  if z <? 0 then None else Some (Z.to_N z).

Definition abs_state (cg : c_graph) : state :=
  fun i => abs_val (cval (cnodes cg i)).

Definition c_graph_wf (cg : c_graph) : Prop :=
  (3 <= cn cg)%nat /\
  (forall j, (j < 3)%nat -> byte_z (cinputs cg j)) /\
  (ctable cg = table) /\
  (forall i, (i < cn cg)%nat ->
     let q := cnodes cg i in
     (cval q = -1 \/ byte_z (cval q)) /\
     ((3 <= i)%nat ->
       cp0 q < Z.of_nat i /\ cp1 q < Z.of_nat i)).

(* Faithful model of graph.c op(mode, table, a, b) *)
Definition c_op (mode : Z) (t : list N) (a b : Z) : Z :=
  if Z.eqb mode 2 then
    Z.of_N (splitop t (Z.to_N a) (Z.to_N b))
  else
    Z.of_N (nand 8 (Z.to_N a) (Z.to_N b)).

(* Faithful model of graph.c compute(g, i) *)
Definition c_compute_val (cg : c_graph) (vals : nat -> Z) (i : nat) : Z :=
  let q := cnodes cg i in
  if con q then
    if Nat.ltb i 3 then cinputs cg i
    else if (0 <=? cp0 q) && (0 <=? cp1 q) then
      let a := vals (Z.to_nat (cp0 q)) in
      let b := vals (Z.to_nat (cp1 q)) in
      if (0 <=? a) && (0 <=? b) then c_op (cmode cg) (ctable cg) a b
      else -1
    else -1
  else -1.

(* Helper: nand 8 and splitop on bytes stay < 256 *)
Lemma nand8_bound (x y : N) : (x < 256)%N -> (y < 256)%N -> (nand 8 x y < 256)%N.
Proof.
  intros X Y.
  assert (Heq : nand 8 x y = ((nand 8 x y) mod (2 ^ 8))%N).
  { apply N.bits_inj. intro k.
    destruct (N.lt_ge_cases k 8%N) as [K|K].
    - rewrite N.mod_pow2_bits_low by exact K. reflexivity.
    - rewrite N.mod_pow2_bits_high by exact K.
      rewrite packed by assumption.
      destruct (N.ltb_spec k 8%N); [lia|reflexivity]. }
  rewrite Heq. apply N.mod_lt. discriminate.
Qed.

Lemma splitop_eq_packed (x y : N) :
  (x < 256)%N -> (y < 256)%N ->
  splitop table x y = packedOp x y.
Proof.
  intros X Y.
  exact (proj2 (representations x y X Y)).
Qed.

Theorem c_op_refines (mode : Z) (a b : Z) :
  byte_z a -> byte_z b ->
  byte_z (c_op mode table a b) /\
  Z.to_N (c_op mode table a b) = packedOp (Z.to_N a) (Z.to_N b).
Proof.
  intros [Ha0 Ha1] [Hb0 Hb1].
  assert (Xa : (Z.to_N a < 256)%N) by lia.
  assert (Xb : (Z.to_N b < 256)%N) by lia.
  unfold c_op, byte_z.
  destruct (Z.eqb mode 2).
  - rewrite splitop_eq_packed by assumption.
    pose proof (nand8_bound (Z.to_N a) (Z.to_N b) Xa Xb) as Bnd.
    unfold packedOp. rewrite N2Z.id. split; [lia|reflexivity].
  - pose proof (nand8_bound (Z.to_N a) (Z.to_N b) Xa Xb) as Bnd.
    unfold packedOp. rewrite N2Z.id. split; [lia|reflexivity].
Qed.

Lemma R_val_abs (z : Z) :
  (z = -1 \/ byte_z z) -> R_val z (abs_val z).
Proof.
  intros [H | H]; unfold R_val, abs_val.
  - subst. reflexivity.
  - destruct H as [H0 H1]. destruct (Z.ltb_spec z 0); [lia|split; [split; assumption|reflexivity]].
Qed.

Lemma byte_small_mod (x : N) : (x < 256)%N -> byte x = x.
Proof.
  intro H. unfold byte. apply N.mod_small. exact H.
Qed.

Theorem c_compute_step_refines (cg : c_graph) (vals : nat -> Z) (s : state) (i : nat) :
  c_graph_wf cg ->
  (i < cn cg)%nat ->
  (forall j, (j < i)%nat -> R_val (vals j) (s j)) ->
  R_val (c_compute_val cg vals i)
        (Propagate.compute packedOp (abs_node cg i) s).
Proof.
  intros [Hn [Hinp [Htab Hnodes]]] Hi Hvals.
  unfold c_compute_val, abs_node, c_opt_parent.
  destruct (cnodes cg i) as [p0 p1 on v d] eqn:Hq. cbn [cp0 cp1 con cval cdirty] in *.
  destruct on.
  - destruct (Nat.ltb i 3) eqn:Ei3.
    + apply Nat.ltb_lt in Ei3. cbn [Propagate.compute R_val].
      pose proof (Hinp i Ei3) as [Bi0 Bi1].
      rewrite byte_small_mod by lia.
      split; [split; assumption|reflexivity].
    + apply Nat.ltb_ge in Ei3. rename Ei3 into I3.
      destruct (Hnodes i Hi) as [_ Hdag].
      rewrite Hq in Hdag. simpl in Hdag.
      destruct (Hdag I3) as [Hp0 Hp1].
      destruct (p0 <? 0) eqn:Ep0.
      * apply Z.ltb_lt in Ep0.
        replace (0 <=? p0) with false by (symmetry; apply Z.leb_gt; lia).
        cbn [Propagate.compute get andb R_val]. reflexivity.
      * apply Z.ltb_ge in Ep0.
        replace (0 <=? p0) with true by (symmetry; apply Z.leb_le; lia).
        destruct (p1 <? 0) eqn:Ep1.
        -- apply Z.ltb_lt in Ep1.
           replace (0 <=? p1) with false by (symmetry; apply Z.leb_gt; lia).
           cbn [Propagate.compute get andb].
           destruct (s (Z.to_nat p0)); cbn [R_val]; reflexivity.
        -- apply Z.ltb_ge in Ep1.
           replace (0 <=? p1) with true by (symmetry; apply Z.leb_le; lia).
           cbn [Propagate.compute get andb].
           assert (Hlt0 : (Z.to_nat p0 < i)%nat) by lia.
           assert (Hlt1 : (Z.to_nat p1 < i)%nat) by lia.
           pose proof (Hvals (Z.to_nat p0) Hlt0) as Rv0.
           pose proof (Hvals (Z.to_nat p1) Hlt1) as Rv1.
           destruct (s (Z.to_nat p0)) as [x|] eqn:Es0;
           destruct (s (Z.to_nat p1)) as [y|] eqn:Es1.
           ++ destruct Rv0 as [[Ba0 Ba1] Ea]. destruct Rv1 as [[Bb0 Bb1] Eb].
              replace (0 <=? vals (Z.to_nat p0)) with true by (symmetry; apply Z.leb_le; lia).
              replace (0 <=? vals (Z.to_nat p1)) with true by (symmetry; apply Z.leb_le; lia).
              cbn [andb R_val]. rewrite Htab.
              destruct (c_op_refines (cmode cg) (vals (Z.to_nat p0)) (vals (Z.to_nat p1))
                          (conj Ba0 Ba1) (conj Bb0 Bb1)) as [Bop Eop].
              subst x y. unfold byte. rewrite !N.mod_small by lia.
              split; [exact Bop|exact Eop].
           ++ destruct Rv0 as [[Ba0 Ba1] _].
              replace (0 <=? vals (Z.to_nat p0)) with true by (symmetry; apply Z.leb_le; lia).
              cbn [R_val] in Rv1. rewrite Rv1. cbn [andb R_val]. reflexivity.
           ++ cbn [R_val] in Rv0. rewrite Rv0. cbn [andb R_val]. reflexivity.
           ++ cbn [R_val] in Rv0. rewrite Rv0. cbn [andb R_val]. reflexivity.
  - destruct (Nat.ltb i 3); cbn [Propagate.compute R_val]; reflexivity.
Qed.

(* Sequential pass over 0..k-1 matching graph.c:
   for (int i = 0; i < g->n; i++) if (g->nodes[i].dirty) compute(g, i); *)
Fixpoint c_pass (cg : c_graph) (dirty : nat -> bool) (init : nat -> Z) (k : nat) : nat -> Z :=
  match k with
  | 0%nat => init
  | S m =>
      let prev := c_pass cg dirty init m in
      fun i => if Nat.eqb i m then
        if dirty m then c_compute_val cg prev m else init m
      else prev i
  end.

Lemma c_pass_row (cg : c_graph) (dirty : nat -> bool) (init : nat -> Z) (k i : nat) :
  (i < k)%nat ->
  c_pass cg dirty init k i =
  if dirty i then c_compute_val cg (c_pass cg dirty init i) i else init i.
Proof.
  induction k as [|m IH]; intro H; [lia|].
  cbn [c_pass]. destruct (Nat.eqb_spec i m).
  - subst. reflexivity.
  - apply IH. lia.
Qed.

Theorem c_pass_refines_propagate (cg : c_graph) (dirty : nat -> bool)
  (init : nat -> Z) (cache : state) (k : nat) :
  c_graph_wf cg ->
  (k <= cn cg)%nat ->
  (forall i, (i < k)%nat -> R_val (init i) (cache i)) ->
  forall i, (i < k)%nat ->
    R_val (c_pass cg dirty init k i)
          (Propagate.pass splitOp (abs_node cg) dirty cache k i).
Proof.
  intros Hwf.
  induction k as [m IH] using lt_wf_ind.
  intros Hk Hinit i Hi.
  rewrite c_pass_row by assumption.
  rewrite Propagate.row by assumption.
  destruct (dirty i) eqn:Ed.
  - assert (Hprev : forall j, (j < i)%nat ->
      R_val (c_pass cg dirty init i j)
            (Propagate.pass splitOp (abs_node cg) dirty cache i j)).
    { intros j Hj. apply IH; try lia.
      intros r Hr. apply Hinit. lia. }
    pose proof (c_compute_step_refines cg (c_pass cg dirty init i)
                  (Propagate.pass splitOp (abs_node cg) dirty cache i) i
                  Hwf ltac:(lia) Hprev) as Hstep.
    replace (Propagate.compute splitOp (abs_node cg i)
               (Propagate.pass splitOp (abs_node cg) dirty cache i))
      with (Propagate.compute packedOp (abs_node cg i)
               (Propagate.pass splitOp (abs_node cg) dirty cache i)).
    + exact Hstep.
    + symmetry. apply Propagate.local_eq. intros j _. reflexivity.
  - apply Hinit. exact Hi.
Qed.

(* Observable output buffer: values[0..n-1] *)
Definition c_obs_buffer (vals : nat -> Z) (n : nat) : list Z :=
  map vals (seq 0 n).

Theorem c_selective_pass_matches_dense (cg : c_graph) (o : net)
  (dirty : nat -> bool) (init : nat -> Z) (cache : state) :
  c_graph_wf cg ->
  Propagate.dag (abs_node cg) (cn cg) ->
  Propagate.safe o (abs_node cg) (cn cg) dirty ->
  (forall i, (i < cn cg)%nat -> R_val (init i) (cache i)) ->
  (forall i, (i < cn cg)%nat -> dirty i = false -> cache i = Propagate.dense o (cn cg) i) ->
  forall i, (i < cn cg)%nat ->
    R_val (c_pass cg dirty init (cn cg) i)
          (Propagate.dense (abs_node cg) (cn cg) i).
Proof.
  intros Hwf Hdag Hsafe Hinit Hcache i Hi.
  pose proof (c_pass_refines_propagate cg dirty init cache (cn cg) Hwf ltac:(lia) Hinit i Hi) as Href.
  rewrite (Propagate.selective o (abs_node cg) (cn cg) dirty cache Hdag Hsafe Hcache i Hi) in Href.
  exact Href.
Qed.

(* Connect Admit.admitted directly to the concrete C observable output byte *)
Theorem c_admitted_transfer_refines (n : nat) (z : sample) (q : stage) (i : nat)
  (cg_target : c_graph) (dirty : nat -> bool) (init : nat -> Z) (cache : state) :
  test n z = true ->
  In i (Admit.allowed n q z) ->
  cn cg_target = n ->
  abs_node cg_target = topology (fresh z) ->
  c_graph_wf cg_target ->
  Propagate.dag (abs_node cg_target) n ->
  Propagate.safe (topology (old z)) (abs_node cg_target) n dirty ->
  (forall j, (j < n)%nat -> R_val (init j) (cache j)) ->
  (forall j, (j < n)%nat -> dirty j = false -> cache j = Propagate.dense (topology (old z)) n j) ->
  (i < n)%nat ->
  R_val (c_pass cg_target dirty init n i) (values (old z) i).
Proof.
  intros Htest Hin Hn Habs Hwf Hdag Hsafe Hinit Hcache Hi.
  pose proof (Admit.admitted n z Htest q i Hin) as [[Hcorr _] _].
  unfold Admit.retained, Admit.target in Hcorr. cbn [Admit.obs Admit.slot] in Hcorr.
  rewrite Hcorr. rewrite <- Habs.
  rewrite <- Hn in *.
  apply (c_selective_pass_matches_dense cg_target (topology (old z)) dirty init cache
           Hwf Hdag Hsafe Hinit Hcache i Hi).
Qed.

Print Assumptions c_op_refines.
Print Assumptions c_compute_step_refines.
Print Assumptions c_selective_pass_matches_dense.
Print Assumptions c_admitted_transfer_refines.
