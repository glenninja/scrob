// TMDB:s genre-id. Filmer och serier har delvis olika id, så varje chip täcker båda.
export const GENRE_CHIPS = [
  { id: "spannande", namn: "Spännande", genrer: [28, 53, 80, 9648, 10759] },
  { id: "komedi", namn: "Komedi", genrer: [35] },
  { id: "drama", namn: "Drama", genrer: [18] },
  { id: "scifi", namn: "Sci-fi och fantasy", genrer: [878, 14, 10765] },
  { id: "skrack", namn: "Skräck", genrer: [27] },
  { id: "mysigt", namn: "Mysigt", genrer: [10751, 10749, 16] },
  { id: "dokumentar", namn: "Dokumentär", genrer: [99] },
] as const;
