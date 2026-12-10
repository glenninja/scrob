// Scrob Mobile – texts for the area "title" in Swedish and English. See ../i18n.ts.
import { defineTexts } from "../i18n.ts";

export const title = defineTexts({
  // The title page ([type]/[id].astro)
  "title.page.fallbackTitle": "Titel",
  "title.page.movie": "Film",
  "title.page.series": "Serie",
  "title.page.seasonCount": (p) => `${p.count} ${Number(p.count) === 1 ? "säsong" : "säsonger"}`,
  "title.page.watchedWhen": "sedd {when}",
  "title.page.director": "Regi",
  "title.page.createdBy": "Skapad av",
  "title.page.cast": "Med",
  "title.page.originalTitle": "Originaltitel",
  "title.page.request": "Begär",
  "title.page.requestSeasons": "Begär säsonger",
  "title.page.featuredReason": "Utvald i Utforska: {reason}",
  "title.page.synced": "Synkas från Jellyfin och Infuse.",
  "title.page.notWatched": "Inte sedd än.",
  "title.page.watchedElsewhere": "Sett någon annanstans?",
  "title.page.error": "Titeln gick inte att hämta. Gå tillbaka och försök igen.",

  // The lower part (more.astro)
  "title.more.similarMovies": "Liknande filmer",
  "title.more.similarSeries": "Liknande serier",
  "title.more.moreFrom": "Mer av {name}",

  // Trailer (more.astro, TrailerPlayer.astro, trailer.ts)
  "title.trailer.name": "Trailer",
  "title.trailer.close": "Stäng trailern",
  "title.trailer.openYouTube": "Öppna i YouTube",

  // The rating button and panel
  "title.rating.emptySmall": "Betyg",
  "title.rating.emptyLarge": "Sätt betyg",
  "title.rating.yours": "Ditt betyg",
  "title.rating.heading": "Betyg",
  "title.rating.question": "Vad tyckte du?",
  "title.rating.scale": "Betyg 1 till 10",
  "title.rating.value": "{n} av 10",
  "title.rating.remove": "Ta bort betyget",
  "title.rating.cancel": "Avbryt",

  // The request panel
  "title.request.heading": "Begär",
  "title.request.cancel": "Avbryt",
  "title.request.submit": "Begär",

  // Seasons
  "title.seasons.heading": "Säsonger",
  "title.seasons.choose": "Välj säsong",
  "title.seasons.done": ", sedd",
  "title.seasons.season": "Säsong {number}",
  "title.seasons.seasonName": "{name} säsong {number}",
  "title.seasons.progress": (p) =>
    `${p.watched} av ${p.count} sedda${Number(p.notAired) > 0 ? `, ${p.notAired} inte sända än` : ""}`,
  "title.seasons.inJellyfin": ", i Jellyfin",
  "title.seasons.episodeWatched": ", sett",
  "title.seasons.episodeNotWatched": ", inte sett",
  "title.seasons.episodeNotAired": ", inte sänt än",
  "title.seasons.comingSoon": "kommer",
  "title.seasons.footer": "Bockas av automatiskt från Jellyfin och Infuse.",
  "title.seasons.watchedElsewhere": "Sett någon annanstans?",
}, {
  "title.page.fallbackTitle": "Title",
  "title.page.movie": "Movie",
  "title.page.series": "Series",
  "title.page.seasonCount": (p) => `${p.count} ${Number(p.count) === 1 ? "season" : "seasons"}`,
  "title.page.watchedWhen": "watched {when}",
  "title.page.director": "Director",
  "title.page.createdBy": "Created by",
  "title.page.cast": "Starring",
  "title.page.originalTitle": "Original title",
  "title.page.request": "Request",
  "title.page.requestSeasons": "Request seasons",
  "title.page.featuredReason": "Featured in Explore: {reason}",
  "title.page.synced": "Synced from Jellyfin and Infuse.",
  "title.page.notWatched": "Not watched yet.",
  "title.page.watchedElsewhere": "Watched it elsewhere?",
  "title.page.error": "Couldn't load the title. Go back and try again.",

  "title.more.similarMovies": "Similar movies",
  "title.more.similarSeries": "Similar series",
  "title.more.moreFrom": "More from {name}",

  "title.trailer.name": "Trailer",
  "title.trailer.close": "Close trailer",
  "title.trailer.openYouTube": "Open in YouTube",

  "title.rating.emptySmall": "Rate",
  "title.rating.emptyLarge": "Rate",
  "title.rating.yours": "Your rating",
  "title.rating.heading": "Rating",
  "title.rating.question": "What did you think?",
  "title.rating.scale": "Rating 1 to 10",
  "title.rating.value": "{n} out of 10",
  "title.rating.remove": "Remove rating",
  "title.rating.cancel": "Cancel",

  "title.request.heading": "Request",
  "title.request.cancel": "Cancel",
  "title.request.submit": "Request",

  "title.seasons.heading": "Seasons",
  "title.seasons.choose": "Choose season",
  "title.seasons.done": ", watched",
  "title.seasons.season": "Season {number}",
  "title.seasons.seasonName": "{name} season {number}",
  "title.seasons.progress": (p) =>
    `${p.watched} of ${p.count} watched${Number(p.notAired) > 0 ? `, ${p.notAired} not aired yet` : ""}`,
  "title.seasons.inJellyfin": ", in Jellyfin",
  "title.seasons.episodeWatched": ", watched",
  "title.seasons.episodeNotWatched": ", not watched",
  "title.seasons.episodeNotAired": ", not aired yet",
  "title.seasons.comingSoon": "TBA",
  "title.seasons.footer": "Checked off automatically from Jellyfin and Infuse.",
  "title.seasons.watchedElsewhere": "Watched it elsewhere?",
});
