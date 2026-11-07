;;; kmcp.lsp - LISP side of the kenak-mcp bridge to 4M GCAD (IntelliCAD).
;;;
;;; The MCP server writes a request file req_<id>.lsp into the bridge folder and types
;;;   (load "C:/kenak-ai-work/gcad_bridge/req_<id>.lsp")
;;; into GCAD's command line. The request loads this library once, evaluates its body inside
;;; kmcp:run and writes the JSON answer to resp_<id>.json, then an empty done_<id>.txt marker.
;;; Files are written in the Windows ANSI code page (cp1253 on Greek Windows).

(setq kmcp:version "0.1.0")

;;; ------------------------------------------------------------------ JSON
(defun kmcp:json-str (s / i n c code out)
  (setq out '() i 1 n (strlen s))
  (while (<= i n)
    (setq c (substr s i 1) code (ascii c))
    (setq out
      (cons
        (cond
          ((= code 92) "\\\\")
          ((= code 34) "\\\"")
          ((= code 10) "\\n")
          ((= code 13) "\\r")
          ((= code 9) "\\t")
          ((and (> code 0) (< code 32)) " ")
          (t c))
        out))
    (setq i (1+ i)))
  (strcat "\"" (apply 'strcat (reverse out)) "\""))

(defun kmcp:num (x)
  (cond
    ((= (type x) 'INT) (itoa x))
    (t (rtos x 2 10))))

(defun kmcp:handle (e / d)
  (if (setq d (entget e)) (cdr (assoc 5 d)) ""))

(defun kmcp:pointp (v)
  (and (listp v) v (vl-list-length v) (<= 2 (length v) 3)
       (apply 'and (mapcar 'numberp v))))

(defun kmcp:dotted-p (v)
  (and (listp v) v (cdr v) (atom (cdr v)) (not (listp (cdr v)))))

(defun kmcp:json (v)
  (cond
    ((null v) "null")
    ((= v t) "true")
    ((= (type v) 'STR) (kmcp:json-str v))
    ((numberp v) (kmcp:num v))
    ((= (type v) 'ENAME) (kmcp:json-str (kmcp:handle v)))
    ((= (type v) 'PICKSET) (kmcp:json-str (strcat "<selection set, " (itoa (sslength v)) " entities>")))
    ((= (type v) 'SYM) (kmcp:json-str (vl-princ-to-string v)))
    ((kmcp:dotted-p v) (strcat "[" (kmcp:json (car v)) "," (kmcp:json (cdr v)) "]"))
    ((listp v) (strcat "[" (kmcp:join (mapcar 'kmcp:json v) ",") "]"))
    (t (kmcp:json-str (vl-princ-to-string v)))))

(defun kmcp:join (lst sep / out)
  (setq out "")
  (foreach s lst
    (setq out (if (= out "") s (strcat out sep s))))
  out)

(defun kmcp:obj (pairs)
  ;; pairs: list of (key . json-string)
  (strcat "{" (kmcp:join (mapcar '(lambda (p) (strcat (kmcp:json-str (car p)) ":" (cdr p))) pairs) ",") "}"))

;;; ------------------------------------------------------------------ entities
(defun kmcp:group-json (g)
  ;; one DXF group (code . value) as [code, value]
  (strcat "[" (itoa (car g)) "," (kmcp:json (cdr g)) "]"))

(defun kmcp:xdata-json (xd / apps)
  ;; xd: (-3 ("APP" (1000 . "x") ...) ...)
  (setq apps '())
  (foreach app (cdr xd)
    (setq apps (cons (cons (car app) (strcat "[" (kmcp:join (mapcar 'kmcp:group-json (cdr app)) ",") "]")) apps)))
  (kmcp:obj (reverse apps)))

(defun kmcp:ent (e with-xdata / d xd groups)
  (setq d (if with-xdata (entget e '("*")) (entget e)))
  (setq xd (assoc -3 d))
  (setq groups '())
  (foreach g d
    (if (and (/= (car g) -3) (/= (car g) -1) (/= (car g) 330) (/= (car g) 360))
      (setq groups (cons (kmcp:group-json g) groups))))
  (kmcp:obj
    (append
      (list
        (cons "handle" (kmcp:json-str (cdr (assoc 5 d))))
        (cons "type" (kmcp:json-str (cdr (assoc 0 d))))
        (cons "layer" (kmcp:json (cdr (assoc 8 d))))
        (cons "dxf" (strcat "[" (kmcp:join (reverse groups) ",") "]")))
      (if xd (list (cons "xdata" (kmcp:xdata-json xd)))))))

(defun kmcp:select (flt)
  (if flt (ssget "_X" flt) (ssget "_X")))

(defun kmcp:list-entities (flt offset limit with-xdata / ss n i out)
  (setq ss (kmcp:select flt) n (if ss (sslength ss) 0) i offset out '())
  (while (and (< i n) (< i (+ offset limit)))
    (setq out (cons (kmcp:ent (ssname ss i) with-xdata) out) i (1+ i)))
  (kmcp:obj (list (cons "total" (itoa n)) (cons "offset" (itoa offset))
                  (cons "entities" (strcat "[" (kmcp:join (reverse out) ",") "]")))))

(defun kmcp:count-by (flt code / ss n i key counts entry)
  (setq ss (kmcp:select flt) n (if ss (sslength ss) 0) i 0 counts '())
  (while (< i n)
    (setq key (cdr (assoc code (entget (ssname ss i)))))
    (if (null key) (setq key "?"))
    (if (setq entry (assoc key counts))
      (setq counts (subst (cons key (1+ (cdr entry))) entry counts))
      (setq counts (cons (cons key 1) counts)))
    (setq i (1+ i)))
  (kmcp:obj (mapcar '(lambda (p) (cons (car p) (itoa (cdr p)))) counts)))

(defun kmcp:table (name / rec out)
  (setq out '() rec (tblnext name t))
  (while rec
    (setq out (cons rec out) rec (tblnext name)))
  (reverse out))

(defun kmcp:layers ( / out)
  (setq out '())
  (foreach rec (kmcp:table "LAYER")
    (setq out (cons (kmcp:obj (list (cons "name" (kmcp:json (cdr (assoc 2 rec))))
                                    (cons "color" (kmcp:json (abs (cdr (assoc 62 rec)))))
                                    (cons "on" (if (< (cdr (assoc 62 rec)) 0) "false" "true"))
                                    (cons "frozen" (if (= 1 (logand 1 (cdr (assoc 70 rec)))) "true" "false"))
                                    (cons "locked" (if (= 4 (logand 4 (cdr (assoc 70 rec)))) "true" "false"))
                                    (cons "linetype" (kmcp:json (cdr (assoc 6 rec))))))
                    out)))
  (strcat "[" (kmcp:join (reverse out) ",") "]"))

(defun kmcp:names (table / out)
  (setq out '())
  (foreach rec (kmcp:table table) (setq out (cons (cdr (assoc 2 rec)) out)))
  (reverse out))

(defun kmcp:info ( / vars)
  (setq vars '("DWGNAME" "DWGPREFIX" "ACADVER" "DBMOD" "INSUNITS" "LUNITS" "LUPREC" "AUNITS" "MEASUREMENT"
               "EXTMIN" "EXTMAX" "LIMMIN" "LIMMAX" "CLAYER" "CTAB" "TILEMODE" "CECOLOR" "TEXTSIZE" "TEXTSTYLE"
               "UCSORG" "ELEVATION" "SDI" "FILEDIA" "CMDECHO" "DWGCODEPAGE" "SYSCODEPAGE" "PRODUCT" "PLATFORM"))
  (kmcp:obj
    (list
      (cons "variables" (kmcp:obj (mapcar '(lambda (v) (cons v (kmcp:json (getvar v)))) vars)))
      (cons "layers" (kmcp:layers))
      (cons "blocks" (kmcp:json (vl-remove-if '(lambda (n) (= (substr n 1 1) "*")) (kmcp:names "BLOCK"))))
      (cons "registered_apps" (kmcp:json (kmcp:names "APPID")))
      (cons "text_styles" (kmcp:json (kmcp:names "STYLE")))
      (cons "linetypes" (kmcp:json (kmcp:names "LTYPE")))
      (cons "entity_types" (kmcp:count-by nil 0))
      (cons "entities_by_layer" (kmcp:count-by nil 8)))))

;;; ------------------------------------------------------------------ request runner
(defun kmcp:write (path text / f)
  (if (setq f (open path "w"))
    (progn (write-line text f) (close f) t)))

(defun kmcp:run (dir id thunk / res out)
  (setq res (vl-catch-all-apply thunk '()))
  (if (vl-catch-all-error-p res)
    (setq out (kmcp:obj (list (cons "ok" "false") (cons "error" (kmcp:json-str (vl-catch-all-error-message res))))))
    (setq out (kmcp:obj (list (cons "ok" "true") (cons "result" (if (= (type res) 'STR) res (kmcp:json res)))))))
  (kmcp:write (strcat dir "/resp_" id ".json") out)
  (kmcp:write (strcat dir "/done_" id ".txt") "done")
  (princ))

(defun kmcp:raw (s)
  ;; mark a string as already-encoded JSON (kmcp:run passes strings through unchanged)
  s)

(princ)
