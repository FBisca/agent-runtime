# Search the source before the large files

A search read files in path order until its byte bound. In a repository with many
images, that left out every source file sorted after them.

- Restricted source evidence: read named files first, then the smallest. Keep the
  bounds, the permitted scope and the recorded gap. Prove it with a large file that
  sorts before the only match.
