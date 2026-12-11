from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class LibraryCreateRequest(BaseModel):
    name: str = Field(description="Library name")
    description: Optional[str] = Field(default=None, description="Library description")
    is_public: bool = Field(default=False, description="Is public")


class LibraryUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, description="Library name")
    description: Optional[str] = Field(default=None, description="Library description")
    is_public: Optional[bool] = Field(default=None, description="Is public")


class LibraryItem(BaseModel):
    id: str = Field(description="Library ID")
    name: str = Field(description="Library name")
    description: Optional[str] = Field(default=None, description="Library description")
    is_public: bool = Field(description="Is public")


class LibraryExportRequest(BaseModel):
    save_dir: str = Field(
        min_length=1,
        max_length=1024,
        description="Folder on the machine running the app to write library.zip to, e.g. a "
        "drive with more room; nothing is built on the system drive on the way",
    )
    nsfw: Literal["include", "exclude", "only"] = Field(
        default="include",
        description="Keep NSFW novels (include), leave them out (exclude), or export only them",
    )
    complete_only: bool = Field(
        default=False,
        description="Only novels with every chapter downloaded, in a book that holds them all",
    )
    per_part: Optional[int] = Field(
        default=None,
        ge=1,
        le=1_000_000,
        description="Novels in each ZIP: the library is split into parts of this many, "
        "library-part-01-of-NN.zip and on; blank makes one ZIP",
    )
    video: Literal["include", "exclude", "only"] = Field(
        default="include",
        description="Anime and films, which are video files many times the size of books: "
        "put them in (include), leave them out (exclude), or make a ZIP of only them",
    )
    kinds: Optional[List[Literal["novel", "manga", "anime", "movie", "tv"]]] = Field(
        default=None,
        description="Only titles of these kinds; blank is every kind",
    )
    novel_ids: Optional[List[str]] = Field(
        default=None,
        max_length=100_000,
        description="Only these novels of the library (their ids); blank is every title",
    )


class ImportFileRequest(BaseModel):
    path: str = Field(
        min_length=1,
        max_length=1024,
        description="A ZIP or e-book on the machine running the app, imported where it is",
    )


class ImportVideosRequest(BaseModel):
    path: str = Field(
        min_length=1,
        max_length=1024,
        description="A video file (a film) or a folder of them (a show, with its seasons in "
        "folders or named S01E02) on the machine running the app",
    )
    title: Optional[str] = Field(
        default=None, max_length=300, description="Its title; blank takes the file's or folder's"
    )
    kind: Optional[Literal["movie", "tv"]] = Field(
        default=None, description="A film or a show; blank: one video is a film, several a show"
    )
    delete_originals: bool = Field(
        default=False,
        description="Delete each video file once the library has its copy, to free the space",
    )


class NewFolderRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1024, description="Folder to make it in")
    name: str = Field(min_length=1, max_length=255, description="Name of the new folder")


class LibraryUseRequest(BaseModel):
    folder: str = Field(
        min_length=1,
        max_length=1024,
        description="Folder on the machine running the app that already holds a library "
        "(one moved there before); the app runs from it after its next start",
    )


class LibraryZipRequest(BaseModel):
    save_dir: Optional[str] = Field(
        default=None,
        max_length=1024,
        description="Folder on the machine running the app to write library.zip to; "
        "blank keeps it in the data folder, to be downloaded",
    )
    nsfw: Literal["include", "exclude", "only"] = Field(
        default="include",
        description="Keep NSFW novels (include), leave them out (exclude), or export only them",
    )
    complete_only: bool = Field(
        default=False,
        description="Only novels with every chapter downloaded, in a book that holds them all",
    )
    per_part: Optional[int] = Field(
        default=None,
        ge=1,
        le=1_000_000,
        description="Novels in each ZIP: the library is split into parts of this many, "
        "library-part-01-of-NN.zip and on; blank makes one ZIP",
    )
    video: Literal["include", "exclude", "only"] = Field(
        default="include",
        description="Anime and films, which are video files many times the size of books: "
        "put them in (include), leave them out (exclude), or make a ZIP of only them",
    )
    kinds: Optional[List[Literal["novel", "manga", "anime", "movie", "tv"]]] = Field(
        default=None,
        description="Only titles of these kinds; blank is every kind",
    )
    novel_ids: Optional[List[str]] = Field(
        default=None,
        max_length=100_000,
        description="Only these novels of the library (their ids); blank is every title",
    )


class LibraryMoveRequest(BaseModel):
    folder: str = Field(
        min_length=1,
        max_length=1024,
        description="Folder on the machine running the app to move the whole library to "
        "(chapters, pages, e-books, exports and the database), e.g. another drive",
    )
