From Coq Require Import List Bool PeanoNat NArith.
Require Import Reach Propagate Binding.
Import ListNotations.
Open Scope nat_scope.

Record frame := Frame { key : N; topology : net; values : state }.
Record change := Change { branch : nat; ordinal : nat; parent : N;
  dest : frame; deps : graph; tree : graph; region : list nat }.
Definition good n x := ordered (topology x) n && rows (topology x) n (values x).
Definition agrees n (a b:state) := forall i, i<n -> a i=b i.
Definition advance n (x:change) s :=
 pass splitOp (topology (dest x)) (fun i=>mem i (region x)) s n.
Definition link n b k f x :=
 (branch x =? b) && (ordinal x =? k) && N.eqb (parent x) (key f) &&
 good n (dest x) && covered (topology f) (topology (dest x)) n (deps x) &&
 check (deps x) n (tree x) (region x).
Fixpoint chain n b k f xs :=
 match xs with
 | [] => true
 | x::tail => link n b k f x && chain n b (S k) (dest x) tail
 end.
(* The next cache is the computed state, never reset to a recorded answer. *)
Fixpoint continuous n b k f live xs : Prop :=
 agrees n live (values f) /\ agrees n live (dense (topology f) n) /\
 match xs with
 | [] => True
 | x::tail => branch x=b /\ ordinal x=k /\ parent x=key f /\
    (forall i, i<n -> mem i (region x)=false -> advance n x live i=live i) /\
    continuous n b (S k) (dest x) (advance n x live) tail
 end.
Theorem continuity n b xs : forall k f live,
 good n f=true -> agrees n live (values f) -> chain n b k f xs=true ->
 continuous n b k f live xs.
Proof.
 induction xs as [|x xs IH]; intros k f live F E C;
 unfold good in F; apply andb_true_iff in F as [O R];
 cbn [continuous]; split; [exact E| |exact E|]; split.
 - intros i I. rewrite E by assumption. exact (rows_ok _ _ _ (order_ok _ _ O) R i I).
 - exact I.
 - intros i I. rewrite E by assumption. exact (rows_ok _ _ _ (order_ok _ _ O) R i I).
 - cbn [chain] in C. apply andb_true_iff in C as [L T].
   unfold link in L. repeat rewrite andb_true_iff in L.
   destruct L as [[[[[B K] P] G] A] W].
   apply Nat.eqb_eq in B,K. apply N.eqb_eq in P.
   split; [exact B|]. split; [exact K|]. split; [exact P|].
   split.
   + intros i I M. unfold advance. apply preserved; assumption.
   + apply IH; [exact G| |exact T].
     apply andb_true_iff in G as [D V].
     assert (J: validates (topology f) (topology (dest x)) n (deps x)
       (tree x) (region x) (values f) (values (dest x))=true).
     { unfold validates. rewrite O,D,A,W,R,V. reflexivity. }
     intros i I. unfold advance.
     rewrite (pass_cache _ _ _ _ _ (order_ok _ _ D) E i I).
     exact (proj1 (proj2 (proj2 (bind_transition _ _ _ _ _ _ _ _ J i I)))).
Qed.

Definition accepts n m f main left right :=
 good n f && (length main =? m) && (length left =? 2) && (length right =? 2) &&
 chain n 1 1 f main && chain n 2 1 f left && chain n 3 1 f right.
Definition complete n m f main left right :=
 length main=m /\ length left=2 /\ length right=2 /\
 continuous n 1 1 f (values f) main /\ continuous n 2 1 f (values f) left /\
 continuous n 3 1 f (values f) right.
Theorem world_sound n m f main left right :
 accepts n m f main left right=true -> complete n m f main left right.
Proof.
 unfold accepts,complete. repeat rewrite andb_true_iff.
 intros [[[[[[F M] L] R] X] Y] Z].
 apply Nat.eqb_eq in M,L,R.
 split; [exact M|]. split; [exact L|]. split; [exact R|].
 split; [apply continuity; auto; intros i I; reflexivity|].
 split; apply continuity; auto; intros i I; reflexivity.
Qed.
Print Assumptions world_sound.
