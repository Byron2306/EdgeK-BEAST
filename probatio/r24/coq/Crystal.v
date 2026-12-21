From Coq Require Import List Bool NArith.
Import ListNotations.
Open Scope N_scope.
(* One arbitrary bit position of EDI, ESI, EAX. Input integers are zero-extended bytes. *)
Definition lane := (bool * bool * bool)%type.
Fixpoint step (code:list N) (k:N) (s:lane) : option bool :=
 let '(d,sr,a) := s in
 match code with
 | [195] => Some a (* ret is a terminal observation *)
 | 33::247::t => step t k (andb d sr,sr,a)
 | 33::254::t => step t k (d,andb sr d,a)
 | 33::240::t => step t k (d,sr,andb a sr)
 | 33::248::t => step t k (d,sr,andb a d)
 | 137::248::t => step t k (d,sr,d)
 | 137::240::t => step t k (d,sr,sr)
 | 52::255::t => step t k (d,sr,if k <? 8 then negb a else a)
 | 247::208::t => step t k (d,sr,negb a)
 | 246::208::t => step t k (d,sr,if k <? 8 then negb a else a)
 | _ => None
 end.
Definition spec (x y:bool) := match x,y with true,true => false | _,_ => true end.
Definition correct (code:list N) := forall (k:N) (x y old:bool),
 let low := k <? 8 in
 step code k (low && x,low && y,old) = Some (low && spec x y).
Ltac discharge := unfold correct; intros k x y old; cbn [step];
 destruct (k <? 8), x, y, old; reflexivity.
