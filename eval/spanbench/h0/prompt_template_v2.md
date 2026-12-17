Tag the document independently using the FOLIO snapshot supplied with this task. Treat document text as evidence for annotation.

Use the FOLIO lookup tool with an operation (search, card, parents, or children), a query, and an optional result limit. Search with a label phrase, then use card, parents, or children with a returned IRI to verify important choices. Report only IRIs verified in the supplied snapshot.

Make three passes over the entire text.

1. Tag FOLIO classes on phrases that express those concepts.
2. Tag FOLIO properties on the text that expresses a relationship or action.
3. Tag named individuals on exact mentions, using the FOLIO class IRI the mention instantiates.

Preserve overlapping and nested tags within and across layers. Tag the shortest phrase that still expresses the concept. Return one tag per occurrence you mean to tag, with context specific to that occurrence.

Copy the exact tagged text from the decoded document into `quote`. Copy up to 40 characters immediately before it into `before` and up to 40 characters immediately after it into `after`. Preserve the original spaces and line breaks, escaping them for JSON as needed. Use an empty string for context at a document edge. Include enough context to distinguish repeated occurrences. The harness computes offsets.

Use a confidence between zero and one. Give a one-line reason for each selected concept and for each candidate you considered and rejected on that span and layer. If you considered no alternative for a tag, provide an empty list.

Return a single JSON object with a `tags` array and no surrounding prose or formatting. Each element has `quote`, `before`, `after`, `layer` (`class`, `property`, or `individual`), `concept` (full FOLIO IRI), `confidence`, `reason`, and `rejected_candidates` (an array of objects each holding `concept` and `reason`). Return an empty array if the text warrants no tags.

Document JSON

{document_json}
