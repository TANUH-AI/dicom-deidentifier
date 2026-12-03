# tanuh-deidentifier

De-identification for training data. One DICOM de-identification standard for Tanuh:
this tool and the data lake follow the same profile.

## Comments and docstrings

Write for someone who knows Python and knows nothing about this codebase or this pipeline.
State what the thing is and what it does; explain the reasoning afterwards, if at all.

**A module docstring says what is in the module and what it is for, in that order, before
anything else.** Open with a plain declarative sentence naming the module's job. Then name
the public functions and classes and say what each one does. Then, if the module only makes
sense in a sequence, say what runs before it and what consumes its output. A reader should be
able to answer "would I import this?" from the first two sentences.

**Design rationale goes last, and only where a reader who does not have it would change the
code wrongly.** A note about a library that behaves unexpectedly, or an ordering that looks
arbitrary and is load-bearing, earns its place. A note defending a choice nobody would
question does not. Never let rationale displace description: a docstring that argues for a
decision without first saying what the module does has not been written yet.

**Do not write "X, not Y"** unless Y is a real alternative that was actually considered, and
then name it as one — "a plain dict would lose insertion order" rather than "a tuple, not a
dict". Contrast with an invented alternative tells the reader nothing about the code and
leaves them wondering what they missed. The same goes for headings and opening lines that
argue a position instead of labelling what follows.

**No aphorisms, no compressed epigrams, no fragments as openers.** "Pure. No I/O, no clock,
no scoring — the caller owns all three." reads well and teaches nothing to someone who does
not already know what the module does. Write the plain version: what it computes, what it
deliberately does not do, and who is responsible for the rest.

**Function and method docstrings** say what the function returns and what it does to get
there, in terms the caller needs. Do not restate the signature in prose. Do not grade the
implementation ("simple", "elegant", "the key insight is"). Do name the conditions under
which it returns nothing, raises, or gives a degenerate answer — those are what callers get
wrong.

**Inline comments** say why a line is the way it is, where that is not evident from the line.
A comment that restates the code is noise.

### Example

Not this:

```python
"""The payload pass: typed values out of a submitted payload, and what it got wrong.

A loop over the record type's field schemas rather than a model class, because the fields
are per-tenant data read from the rulepack and a tenant adding one must not need a code
deploy.
"""
```

It opens with a fragment, offers "rather than a model class" as a contrast with something
nobody proposed, and never says what the module's functions are or when you would call them.

This:

```python
"""Turn one submitted record's raw payload into typed Python values.

`parse_payload` takes a record type and the decoded JSON of a submitted record. It returns
the field values converted to the types the record type declares, together with a violation
for every field it could not convert and every payload key the record type does not declare.
`check_required` reports the declared fields that this record was required to carry and did
not.

These are the first and third steps of an evaluation: `parse_payload` runs before anything
else, `derive` fills in computed fields from its output, and `check_required` runs after
`derive` so that a derived field can satisfy its own requirement.

The field list is read from the record type at runtime rather than declared as a model
class, because tenants add fields by editing the rulepack and must not need a code deploy
to do it.
"""
```
