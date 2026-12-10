// Scrob Mobile – texts for the area "home" in Swedish and English. See ../i18n.ts.
// Also holds the texts of the History page (home.history.*).
import { defineTexts, type Params } from "../i18n.ts";

const num = (v: Params[string]): number => Number(v ?? 0);

/** "1 film", "3 filmer"; empty for zero. */
function count(n: number, one: string, many: string): string {
  return n ? `${n} ${n === 1 ? one : many}` : "";
}

const and = (parts: string[], word: string): string => parts.filter(Boolean).join(` ${word} `);

export const home = defineTexts({
  // Page
  "home.page.title": "Hem",
  "home.page.error": "Hem gick inte att hämta från Scrob. Kontrollera att servern är igång.",
  "home.page.retry": "Försök igen",

  // Just watched
  "home.justWatched.heading": "Nyss sett",
  "home.justWatched.counter": "{n} av {total}",
  "home.justWatched.seasonName": "{title}, säsong {season}",
  "home.justWatched.rateLabel": "Betygsätt {name}",
  "home.justWatched.question": "Vad tyckte du?",
  "home.justWatched.ratingLabel": "{n} av 10",
  "home.justWatched.skip": "Hoppa över",
  "home.justWatched.allDone": "Allt du sett den senaste veckan har betyg.",
  "home.justWatched.rateFailed": "Betyget sparades inte. Försök igen.",
  "home.justWatched.rated": "{name} fick {rating}",
  "home.justWatched.undoRatingFailed": "Det gick inte att ångra betyget.",
  "home.justWatched.skipFailed": "Det gick inte att hoppa över. Försök igen.",
  "home.justWatched.skipped": "Hoppade över {name}",
  "home.undoFailed": "Det gick inte att ångra.",

  // Continue
  "home.continue.heading": "Fortsätt",
  "home.continue.downloading": "Laddas ner",
  "home.continue.downloadingPercent": "Laddas ner {percent} %",
  "home.continue.missing": "Saknas än",
  "home.continue.left": "{time} kvar",
  "home.continue.movie": "Film",
  "home.continue.newEpisodeLabel": "nytt avsnitt",
  "home.continue.newEpisode": "Nytt avsnitt",
  "home.continue.hide": "Dölj",
  "home.continue.hideLabel": "Dölj {title} från Fortsätt",
  "home.continue.hideFailed": "Serien kunde inte döljas. Försök igen.",
  "home.continue.hidden": "{name} dold",

  // New since last visit
  "home.new.heading": "Nytt sen sist",
  "home.new.downloading": "Laddas ner",
  "home.new.downloadingPercent": "Laddas ner, {percent} %",
  "home.new.missing": "Saknas",
  "home.new.new": "nytt",

  // Ready to watch
  "home.ready.calm": "Inget nytt sen sist, och inget du är mitt i.",
  "home.ready.heading": "Redo att se",
  "home.ready.all": "Hela Att se",
  "home.ready.empty": "Inget i Att se finns i Jellyfin just nu.",
  "home.ready.new": "nytt",
  "home.ready.movie": "Film",
  "home.ready.series": "Serie",

  // Coming soon
  "home.comingSoon.heading": "Kommer snart",
  "home.comingSoon.premiere": "Premiär för säsong {season}",
  "home.comingSoon.episodes": (p: Params) =>
    `Säsong ${p.season}, avsnitt ${p.episode}${num(p.count) > 1 ? ` och ${num(p.count) - 1} till` : ""}`,

  // History
  "home.history.title": "Historik",
  "home.history.viewLabel": "Visa",
  "home.history.calendar": "Kalender",
  "home.history.watched": "Sett",
  "home.history.filterLabel": "Visa",
  "home.history.all": "Allt",
  "home.history.movies": "Filmer",
  "home.history.series": "Serier",
  "home.history.unknownDate": "Okänt datum",
  "home.history.watchedError": "Det gick inte att hämta det du sett. Försök igen om en stund.",
  "home.history.watchedLede": (p: Params) =>
    `${and([count(num(p.movies), "film", "filmer"), count(num(p.series), "serie", "serier")], "och")} som du sett men inte har på NAS:en.`,
  "home.history.allOnNas": "Allt du sett finns på NAS:en.",
  "home.history.movie": "Film",
  "home.history.movieFrom": "Film från {year}",
  "home.history.seriesOne": "Serie",
  "home.history.lastFiveWeeks": "Senaste fem veckorna",
  // The heading already names the period, so the line only sums up: amount, time and the series watched most.
  "home.history.lede": (p: Params) => {
    const movies = num(p.movies), episodes = num(p.episodes), minutes = num(p.minutes);
    if (movies + episodes === 0) return "Inget sett de här veckorna.";
    const time = minutes >= 90 ? `ungefär ${Math.round(minutes / 60)} timmar` : minutes > 0 ? `${minutes} min` : "";
    const amount = and([count(episodes, "avsnitt", "avsnitt"), count(movies, "film", "filmer")], "och");
    return `${[amount, time].filter(Boolean).join(", ")}.${p.top ? ` Mest ${p.top}.` : ""}`;
  },
  "home.history.seasonName": "{name} säsong {number}",
  "home.history.dayWatchedMany": "{day}, {count} titlar",
  "home.history.more": "{count} till",
  "home.history.periodLabel": "Period",
  "home.history.back": "Fem veckor bakåt",
  "home.history.forward": "Fem veckor framåt",
  "home.history.calendarLabel": "Kalender för {heading}",
  "home.history.weekdays": "M T O T F L S",
  "home.history.dayWatched": "{day}, sett något",
  "home.history.empty": "Det du ser i Jellyfin och Infuse dyker upp här av sig själv.",
  "home.history.weeksBefore": "Visa veckorna före",
  "home.history.error": "Historiken gick inte att hämta. Försök igen om en stund.",
}, {
  // Page
  "home.page.title": "Home",
  "home.page.error": "Couldn't load Home from Scrob. Check that the server is running.",
  "home.page.retry": "Try again",

  // Just watched
  "home.justWatched.heading": "Just watched",
  "home.justWatched.counter": "{n} of {total}",
  "home.justWatched.seasonName": "{title}, season {season}",
  "home.justWatched.rateLabel": "Rate {name}",
  "home.justWatched.question": "What did you think?",
  "home.justWatched.ratingLabel": "{n} out of 10",
  "home.justWatched.skip": "Skip",
  "home.justWatched.allDone": "Everything you watched in the past week is rated.",
  "home.justWatched.rateFailed": "The rating wasn't saved. Try again.",
  "home.justWatched.rated": "Gave {name} a {rating}",
  "home.justWatched.undoRatingFailed": "Couldn't undo the rating.",
  "home.justWatched.skipFailed": "Couldn't skip. Try again.",
  "home.justWatched.skipped": "Skipped {name}",
  "home.undoFailed": "Couldn't undo.",

  // Continue
  "home.continue.heading": "Continue",
  "home.continue.downloading": "Downloading",
  "home.continue.downloadingPercent": "Downloading {percent}%",
  "home.continue.missing": "Not available yet",
  "home.continue.left": "{time} left",
  "home.continue.movie": "Movie",
  "home.continue.newEpisodeLabel": "new episode",
  "home.continue.newEpisode": "New episode",
  "home.continue.hide": "Hide",
  "home.continue.hideLabel": "Hide {title} from Continue",
  "home.continue.hideFailed": "Couldn't hide the series. Try again.",
  "home.continue.hidden": "{name} hidden",

  // New since last visit
  "home.new.heading": "New since last visit",
  "home.new.downloading": "Downloading",
  "home.new.downloadingPercent": "Downloading, {percent}%",
  "home.new.missing": "Missing",
  "home.new.new": "new",

  // Ready to watch
  "home.ready.calm": "Nothing new since last time, and nothing in progress.",
  "home.ready.heading": "Ready to watch",
  "home.ready.all": "Full watchlist",
  "home.ready.empty": "Nothing on your watchlist is in Jellyfin right now.",
  "home.ready.new": "new",
  "home.ready.movie": "Movie",
  "home.ready.series": "Series",

  // Coming soon
  "home.comingSoon.heading": "Coming soon",
  "home.comingSoon.premiere": "Season {season} premiere",
  "home.comingSoon.episodes": (p: Params) =>
    `Season ${p.season}, episode ${p.episode}${num(p.count) > 1 ? ` and ${num(p.count) - 1} more` : ""}`,

  // History
  "home.history.title": "History",
  "home.history.viewLabel": "View",
  "home.history.calendar": "Calendar",
  "home.history.watched": "Watched",
  "home.history.filterLabel": "Show",
  "home.history.all": "All",
  "home.history.movies": "Movies",
  "home.history.series": "Series",
  "home.history.unknownDate": "Unknown date",
  "home.history.watchedError": "Couldn't load what you've watched. Try again in a moment.",
  "home.history.watchedLede": (p: Params) =>
    `${and([count(num(p.movies), "movie", "movies"), count(num(p.series), "series", "series")], "and")} you've watched but don't have on the NAS.`,
  "home.history.allOnNas": "Everything you've watched is on the NAS.",
  "home.history.movie": "Movie",
  "home.history.movieFrom": "Movie from {year}",
  "home.history.seriesOne": "Series",
  "home.history.lastFiveWeeks": "Last five weeks",
  "home.history.lede": (p: Params) => {
    const movies = num(p.movies), episodes = num(p.episodes), minutes = num(p.minutes);
    if (movies + episodes === 0) return "Nothing watched in these weeks.";
    const time = minutes >= 90 ? `about ${Math.round(minutes / 60)} hours` : minutes > 0 ? `${minutes} min` : "";
    const amount = and([count(episodes, "episode", "episodes"), count(movies, "movie", "movies")], "and");
    return `${[amount, time].filter(Boolean).join(", ")}.${p.top ? ` Mostly ${p.top}.` : ""}`;
  },
  "home.history.seasonName": "{name} season {number}",
  "home.history.dayWatchedMany": "{day}, {count} titles",
  "home.history.more": "{count} more",
  "home.history.periodLabel": "Period",
  "home.history.back": "Five weeks back",
  "home.history.forward": "Five weeks forward",
  "home.history.calendarLabel": "Calendar for {heading}",
  "home.history.weekdays": "M T W T F S S",
  "home.history.dayWatched": "{day}, watched something",
  "home.history.empty": "What you watch in Jellyfin and Infuse shows up here by itself.",
  "home.history.weeksBefore": "Show the weeks before",
  "home.history.error": "Couldn't load your history. Try again in a moment.",
});
