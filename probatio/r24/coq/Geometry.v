From Coq Require Import NArith List Bool Lia.
Require Import Crystal.
Import ListNotations.
Open Scope N_scope.

Definition nand w x y := N.lxor (N.ones w) (N.land x y).
Definition face m x y := N.lxor m (N.land (N.land x m) (N.land y m)).
Definition tetra x y := N.lor (N.lor (face 238 x y) (face 221 x y))
                              (N.lor (face 187 x y) (face 119 x y)).
Lemma face_bit m x y k :
 N.testbit (face m x y) k = (N.testbit m k && spec (N.testbit x k) (N.testbit y k))%bool.
Proof.
 unfold face. rewrite N.lxor_spec, !N.land_spec.
 destruct (N.testbit m k),(N.testbit x k),(N.testbit y k); reflexivity.
Qed.
Lemma gluing x y k :
 N.testbit (tetra x y) k = ((k <? 8) && spec (N.testbit x k) (N.testbit y k))%bool.
Proof.
 unfold tetra. rewrite !N.lor_spec, !face_bit.
 remember (spec _ _) as b.
 assert (H:N.lor (N.lor 238 221) (N.lor 187 119) = N.ones 8) by reflexivity.
 apply (f_equal (fun n => N.testbit n k)) in H. cbn beta in H.
 rewrite !N.lor_spec in H.
 destruct b.
 - rewrite !andb_true_r,H. destruct (k <? 8) eqn:E.
   + apply N.ones_spec_low. now apply N.ltb_lt.
   + apply N.ones_spec_high. now apply N.ltb_ge.
 - rewrite !andb_false_r. reflexivity.
Qed.
Lemma packed x y k : x < 256 -> y < 256 ->
 N.testbit (nand 8 x y) k = ((k <? 8) && spec (N.testbit x k) (N.testbit y k))%bool.
Proof.
 intros X Y. unfold nand. rewrite N.lxor_spec,N.land_spec.
 destruct (k <? 8) eqn:E.
 - apply N.ltb_lt in E. rewrite N.ones_spec_low by lia.
   destruct (N.testbit x k),(N.testbit y k); reflexivity.
 - apply N.ltb_ge in E. rewrite N.ones_spec_high by lia.
   replace (N.testbit x k) with false; [reflexivity|].
   symmetry. replace x with (x mod 2^8) at 1 by (apply N.mod_small; exact X).
   apply N.mod_pow2_bits_high; lia.
Qed.

Definition at4 (t:list N) base a b := nth (N.to_nat (base+16*a+b)) t 16.
Definition ok (t:list N) :=
 forallb (fun i => forallb (fun j =>
 let a:=N.of_nat i in let b:=N.of_nat j in
 (at4 t 0 a b =? nand 4 a b) && (at4 t 256 a b =? nand 4 a b))
 (seq 0 16)) (seq 0 16).
Lemma lookup t a b : ok t = true -> a < 16 -> b < 16 ->
 at4 t 0 a b = nand 4 a b /\ at4 t 256 a b = nand 4 a b.
Proof.
 intros H A B. unfold ok in H.
 rewrite forallb_forall in H. specialize (H (N.to_nat a) ltac:(apply in_seq;lia)).
 rewrite forallb_forall in H. specialize (H (N.to_nat b) ltac:(apply in_seq;lia)).
 rewrite !N2Nat.id, andb_true_iff,!N.eqb_eq in H. exact H.
Qed.
Definition lo x := N.land x (N.ones 4).
Definition hi x := N.shiftr x 4.
Definition splitop t x y :=
 N.lor (at4 t 0 (lo x) (lo y)) (N.shiftl (at4 t 256 (hi x) (hi y)) 4).
Lemma split_bits t x y k : ok t = true -> x < 256 -> y < 256 -> k < 8 ->
 N.testbit (splitop t x y) k = spec (N.testbit x k) (N.testbit y k).
Proof.
 intros T X Y K.
 assert (L:forall a, lo a < 16) by (intro a; unfold lo;rewrite N.land_ones;apply N.mod_lt;lia).
 assert (U:forall a, a < 256 -> hi a < 16) by
  (intros a A;unfold hi; rewrite N.shiftr_div_pow2;apply N.div_lt_upper_bound;lia).
 unfold splitop. rewrite (proj1 (lookup t _ _ T (L x) (L y))),
 (proj2 (lookup t _ _ T (U x X) (U y Y))), N.lor_spec.
 destruct (N.lt_ge_cases k 4) as [B|B].
 - rewrite N.shiftl_spec_low by lia. unfold nand,lo.
   rewrite N.lxor_spec,!N.land_spec,!N.ones_spec_low by lia.
   destruct (N.testbit x k),(N.testbit y k);reflexivity.
 - rewrite N.shiftl_spec_high by lia. unfold nand,lo,hi.
   rewrite !N.lxor_spec,!N.land_spec,N.ones_spec_high by lia.
   rewrite N.ones_spec_low by lia. rewrite !N.shiftr_spec by lia.
   replace (k-4+4) with k by lia.
   destruct (N.testbit x k),(N.testbit y k);reflexivity.
Qed.
Lemma small4 a b k : a < 16 -> 4 <= k -> N.testbit (nand 4 a b) k = false.
Proof.
 intros A K. unfold nand. rewrite N.lxor_spec,N.land_spec,N.ones_spec_high by lia.
 assert (Z:N.testbit a k=false).
 { replace a with (a mod 2^4) at 1 by (apply N.mod_small; exact A).
   apply N.mod_pow2_bits_high;lia. }
 rewrite Z;reflexivity.
Qed.
Lemma split_high t x y k : ok t = true -> x < 256 -> y < 256 -> 8 <= k ->
 N.testbit (splitop t x y) k = false.
Proof.
 intros T X Y K.
 assert (L:forall a, lo a < 16) by (intro a; unfold lo;rewrite N.land_ones;apply N.mod_lt;lia).
 assert (U:forall a, a < 256 -> hi a < 16) by
  (intros a A;unfold hi; rewrite N.shiftr_div_pow2;apply N.div_lt_upper_bound;lia).
 unfold splitop. rewrite (proj1 (lookup t _ _ T (L x) (L y))),
 (proj2 (lookup t _ _ T (U x X) (U y Y))), N.lor_spec.
 rewrite N.shiftl_spec_high by lia.
 rewrite small4 by (try apply L;lia).
 rewrite small4 by (try apply U;lia). reflexivity.
Qed.
Theorem equivalent t x y : ok t = true -> x < 256 -> y < 256 ->
 tetra x y = nand 8 x y /\ splitop t x y = nand 8 x y.
Proof.
 intros T X Y. split;apply N.bits_inj;intro k;rewrite packed by assumption.
 - apply gluing.
 - destruct (k <? 8) eqn:E.
   + apply N.ltb_lt in E. apply split_bits;assumption.
   + apply N.ltb_ge in E. apply split_high;assumption.
Qed.
