From Coq Require Import List Bool NArith PeanoNat Arith.Wf_nat Lia.
Require Import Reach Geometry Bound.
Import ListNotations.
Open Scope nat_scope.
Inductive node :=
 | Input (enabled:bool) (v:N)
 | Gate (enabled:bool) (a b:option nat).
Definition net := nat -> node.
Definition state := nat -> option N.
Definition uses (d:node) (j:nat) :=
 match d with Input _ _ => False | Gate _ a b => a=Some j \/ b=Some j end.
Definition dag (g:net) n := forall i j, i<n -> uses (g i) j -> j<i.
Definition get (s:state) (p:option nat) := match p with None=>None | Some i=>s i end.
Definition byte x := N.modulo x 256.
Definition compute (f:N->N->N) (d:node) (s:state) :=
 match d with
 | Input true v => Some (byte v)
 | Gate true a b =>
   match get s a,get s b with
   | Some x, Some y => Some (f (byte x) (byte y))
   | _,_ => None end
 | _ => None end.
Definition packedOp := nand 8.
Definition splitOp := splitop table.
Lemma local_eq d s t :
 (forall j, uses d j -> s j=t j) ->
 compute splitOp d s = compute packedOp d t.
Proof.
 destruct d as [e v|e a b]; intro H; [reflexivity|].
 assert (A:get s a=get t a) by (destruct a; [apply H;left|]; reflexivity).
 assert (B:get s b=get t b) by (destruct b; [apply H;right|]; reflexivity).
 destruct e; [|reflexivity]. cbn [compute]. rewrite A,B.
 destruct (get t a) as [x|],(get t b) as [y|];try reflexivity.
 f_equal. apply (proj2 (representations (byte x) (byte y)
  ltac:(apply N.mod_lt;discriminate) ltac:(apply N.mod_lt;discriminate))).
Qed.
Fixpoint pass f (g:net) (dirty:nat->bool) (cache:state) (n:nat) : state :=
 match n with
 | 0 => cache
 | S k => let prev := pass f g dirty cache k in
          fun i => if Nat.eqb i k then
            if dirty i then compute f (g i) prev else cache i
            else prev i
 end.
Definition dense g := pass packedOp g (fun _=>true) (fun _=>None).
Lemma row f g d c n i : i<n ->
 pass f g d c n i = if d i then compute f (g i) (pass f g d c i) else c i.
Proof.
 induction n; intro L; [lia|]. cbn [pass].
 destruct (Nat.eqb_spec i n); [subst;reflexivity|apply IHn;lia].
Qed.
Lemma dense_row g n i : i<n -> dense g n i = compute packedOp (g i) (dense g i).
Proof. intro H. unfold dense. rewrite row by assumption. reflexivity. Qed.
Definition safe (o g:net) n (d:nat->bool) :=
 forall i, i<n -> d i=false ->
 o i=g i /\ forall j, uses (g i) j -> d j=false.
Theorem selective o g n d cache :
 dag g n -> safe o g n d ->
 (forall i, i<n -> d i=false -> cache i=dense o n i) ->
 forall i, i<n -> pass splitOp g d cache n i = dense g n i.
Proof.
 intros DAG OK CACHE.
 assert (P:forall m, m<=n -> forall i,i<m -> pass splitOp g d cache m i=dense g m i).
 { induction m using lt_wf_ind. intros L i I.
   rewrite row by assumption. rewrite dense_row by assumption.
   destruct (d i) eqn:E.
   - apply local_eq. intros j U. apply H;try lia. exact (DAG i j ltac:(lia) U).
   - destruct (OK i ltac:(lia) E) as [DEF CLEAN].
     rewrite CACHE by (assumption || lia). rewrite dense_row by lia. rewrite DEF.
     assert (Q:forall j, uses (g i) j -> dense o i j=dense g i j).
     { intros j U. pose proof (DAG i j ltac:(lia) U) as J.
       rewrite <- (H i I ltac:(lia) j J). rewrite row by assumption.
       rewrite (CLEAN j U), CACHE by (try apply CLEAN;try assumption;lia).
       rewrite !dense_row by lia. reflexivity. }
     generalize (g i) Q. intros node0 W.
     destruct node0 as [e v|e a b]; [reflexivity|].
     assert (A:get (dense o i) a=get (dense g i) a) by
      (destruct a;[apply W;left|];reflexivity).
     assert (B:get (dense o i) b=get (dense g i) b) by
      (destruct b;[apply W;right|];reflexivity).
     destruct e; [cbn [compute];rewrite A,B|];reflexivity. }
 apply P;lia.
Qed.

(* Vertex n is a virtual source for the net changes of a whole batch. *)
Definition covers (o g:net) n (edges:graph) :=
 (forall i, i<n -> o i<>g i -> In (n,i) edges) /\
 (forall i j, i<n -> uses (g i) j -> In (j,i) edges).
Theorem certified o g n edges witness region :
 dag g n -> covers o g n edges -> check edges n witness region=true ->
 forall i, i<n ->
 pass splitOp g (fun j=>mem j region) (dense o n) n i = dense g n i.
Proof.
 intros DAG [C E] CH. apply (selective o); [assumption| |auto].
 intros i I M. cbn in M.
 assert (NO: ~path edges n i).
 { intro Z. apply (exact_reach _ _ _ _ CH i) in Z. apply member in Z. congruence. }
 split.
 - assert (D:forall a b:node,{a=b}+{a<>b}).
   { decide equality; try apply Bool.bool_dec; try apply N.eq_dec; decide equality;apply Nat.eq_dec. }
   destruct (D (o i) (g i));auto. exfalso. apply NO.
   eapply Reach.step with (x:=n);[constructor|apply C;assumption].
 - intros j U. destruct (mem j region) eqn:F;[|reflexivity].
   exfalso. apply NO. eapply Reach.step with (x:=j);[|apply E;assumption].
   apply (exact_reach _ _ _ _ CH j),member;assumption.
Qed.
Theorem preserved g n d c i : i<n -> d i=false ->
 pass splitOp g d c n i=c i.
Proof. intros I E. rewrite row by assumption. now rewrite E. Qed.
Definition demo (x:N) (i:nat) :=
 if Nat.eqb i 0 then Input true x else Gate true (Some 0) (Some 0).
Example omitted_child :
 pass splitOp (demo 1) (fun i=>Nat.eqb i 0) (dense (demo 0) 2) 2 1 <>
 dense (demo 1) 2 1.
Proof. vm_compute. discriminate. Qed.
Example stale_seed :
 pass splitOp (demo 1) (fun _=>false) (dense (demo 0) 2) 2 0 <>
 dense (demo 1) 2 0.
Proof. vm_compute. discriminate. Qed.
Example incomplete_refused : check [(2,0);(0,1)] 2 [(2,0)] [2;0]=false.
Proof. reflexivity. Qed.
Print Assumptions selective.
Print Assumptions certified.
Print Assumptions preserved.
