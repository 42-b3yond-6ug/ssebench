use std::ffi::{CStr, CString, OsStr, OsString};
use std::fs::{self, File, OpenOptions};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt, lchown};
use std::path::{Path, PathBuf};

/// Owner to give copied files, as (uid, gid).
pub type Owner = (u32, u32);

/// How many folders inside each other a tree here may have. Each walk has a
/// file open for every level, and the daemon may have no more than 1024.
const MAX_DEPTH: usize = 256;

/// How long a path in a tree here may be, in bytes. No system call takes one of
/// `PATH_MAX`, and the copy that a check works in is at a longer path than the
/// project, by less than the difference.
const MAX_PATH: usize = libc::PATH_MAX as usize - 256;

/// Remove what is deeper than [`MAX_DEPTH`] below `roots` or has a path longer
/// than [`MAX_PATH`], where no project has anything. An agent could otherwise
/// keep its run from being graded with a folder inside a folder, thousands of
/// times. No link is followed and no other file system is entered. What cannot
/// be removed is left, and the first error returned at the end.
pub fn cut_deep_folders(roots: &[&Path]) -> io::Result<()> {
    let mut result = Ok(());
    for root in roots {
        let cut = open_root(root).and_then(|dir| match dir {
            Some(dir) => {
                let dev = fstat(dir.as_raw_fd())?.st_dev;
                cut_below(&dir, root.as_os_str().len(), 1, dev)
            }
            None => Ok(()),
        });
        result = result.and(cut);
    }
    result
}

/// [`cut_deep_folders`] in `dir`, whose path has `length` bytes and whose
/// entries are `depth` levels below the root.
fn cut_below(dir: &OwnedFd, length: usize, depth: usize, dev: libc::dev_t) -> io::Result<()> {
    let mut result = Ok(());
    let mut folders = Vec::new();
    for entry in entries(dir)? {
        let entry = entry?;
        let name = entry.file_name();
        if entry.file_type()?.is_dir() {
            folders.push(name);
        } else if length + 1 + name.len() > MAX_PATH {
            result = result.and(unlink(dir, &cstring(&name)?, 0));
        }
    }
    for name in folders {
        let length = length + 1 + name.len();
        let name = cstring(&name)?;
        let cut = open_dir(dir.as_raw_fd(), &name).and_then(|sub| {
            if fstat(sub.as_raw_fd())?.st_dev != dev {
                Ok(())
            } else if depth >= MAX_DEPTH || length > MAX_PATH {
                empty(&sub, dev)?;
                unlink(dir, &name, libc::AT_REMOVEDIR)
            } else {
                cut_below(&sub, length, depth + 1, dev)
            }
        });
        result = result.and(cut.or_else(|e| if vanished(&e) { Ok(()) } else { Err(e) }));
    }
    result
}

/// Remove everything in `dir`.
///
/// What is in a folder in `dir` is moved to `dir` before the folder is
/// removed, so nothing here depends on how deep the tree is: a fixed number
/// of files is open, every folder is listed and moved at most once, and no
/// path gets longer than that of `dir` and two names. AppArmor, which confines the
/// containers on many systems, denies even root whatever has a longer path
/// than 8192 bytes, and a tree of folders moved into each other can have such
/// paths.
fn empty(dir: &OwnedFd, dev: libc::dev_t) -> io::Result<()> {
    let (mut emptied, mut moved): (u64, u64) = (0, 0);
    loop {
        let mut found = false;
        for entry in entries(dir)? {
            let entry = entry?;
            found = true;
            let name = cstring(&entry.file_name())?;
            if entry.file_type()?.is_dir() {
                remove_folder(dir, &name, dev, &mut moved)?;
            } else {
                unlink(dir, &name, 0)?;
            }
        }
        if !found {
            return Ok(());
        }
        // By their numbers, without listing `dir` for every level: on ext4 a
        // folder that had many entries takes as long to list when it is empty.
        while emptied < moved {
            let name = cstring(OsStr::new(&emptied.to_string()))?;
            remove_folder(dir, &name, dev, &mut moved)?;
            emptied += 1;
        }
    }
}

/// Remove the folder `name` in `dir`, after moving the folders in it to `dir`.
fn remove_folder(dir: &OwnedFd, name: &CStr, dev: libc::dev_t, moved: &mut u64) -> io::Result<()> {
    let sub = match open_dir(dir.as_raw_fd(), name) {
        Err(e) if vanished(&e) => return Ok(()),
        sub => sub?,
    };
    if fstat(sub.as_raw_fd())?.st_dev != dev {
        return Err(io::Error::other("another file system is mounted in it"));
    }
    for entry in entries(&sub)? {
        let entry = entry?;
        let child = cstring(&entry.file_name())?;
        if !entry.file_type()?.is_dir() {
            unlink(&sub, &child, 0)?;
        } else if !move_up(&sub, &child, dir, moved)? {
            // A folder of the image, which overlayfs cannot move. The
            // image decides how many of them are inside each other.
            let folder = open_dir(sub.as_raw_fd(), &child)?;
            if fstat(folder.as_raw_fd())?.st_dev != dev {
                return Err(io::Error::other("another file system is mounted in it"));
            }
            empty(&folder, dev)?;
            unlink(&sub, &child, libc::AT_REMOVEDIR)?;
        }
    }
    unlink(dir, name, libc::AT_REMOVEDIR)
}

/// Move the folder `name` from `from` to `to`, under the next number that is
/// free there. `false` when the file system cannot move it.
fn move_up(from: &OwnedFd, name: &CStr, to: &OwnedFd, next: &mut u64) -> io::Result<bool> {
    loop {
        let number = cstring(OsStr::new(&next.to_string()))?;
        *next += 1;
        // SAFETY: both names are valid NUL-terminated strings.
        let rc = unsafe {
            libc::renameat(
                from.as_raw_fd(),
                name.as_ptr(),
                to.as_raw_fd(),
                number.as_ptr(),
            )
        };
        if rc == 0 {
            return Ok(true);
        }
        let e = io::Error::last_os_error();
        match e.raw_os_error() {
            Some(libc::EXDEV) => return Ok(false),
            // The name is taken.
            Some(libc::EEXIST | libc::ENOTEMPTY | libc::ENOTDIR) => {}
            _ => return Err(e),
        }
    }
}

/// Refuse a folder that is deeper than [`MAX_DEPTH`]: while the agent works,
/// its tree is only read.
fn check_depth(depth: usize) -> io::Result<()> {
    if depth <= MAX_DEPTH {
        return Ok(());
    }
    let what = format!("more than {MAX_DEPTH} folders inside each other");
    Err(io::Error::new(io::ErrorKind::InvalidInput, what))
}

/// Copy the directory tree at `src` to `dst`, which must not exist.
///
/// `src` may be a tree the agent controls and changes while it is copied, so
/// it is walked through directory file descriptors and never follows a
/// symbolic link: links are copied as links, and an entry swapped for a link
/// mid-copy is skipped. FIFOs, sockets and device nodes are not copied.
/// Set-user-ID, set-group-ID and sticky bits are dropped, and the owner gets
/// read and write access to everything, as root had before. With `owner`,
/// every copied entry is given to that user; `dst` itself last, so the copy
/// is complete before the owner can enter it.
pub fn copy_tree(src: &Path, dst: &Path, owner: Option<Owner>) -> io::Result<()> {
    let root = open_dir(libc::AT_FDCWD, &cstring(src.as_os_str())?)?;
    let mode = fstat(root.as_raw_fd())?.st_mode;
    fs::create_dir(dst)?;
    fs::set_permissions(dst, fs::Permissions::from_mode(0o700))?;
    copy_contents(&root, dst, owner, 1)?;
    finish(dst, dir_mode(mode), owner)
}

/// Copy one regular file, following no link, and give it `mode` and `owner`.
pub fn copy_file(src: &Path, dst: &Path, mode: u32, owner: Option<Owner>) -> io::Result<()> {
    let fd = open_file(libc::AT_FDCWD, &cstring(src.as_os_str())?)?;
    let mut input = File::from(fd);
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(dst)?;
    io::copy(&mut input, &mut output)?;
    finish(dst, mode, owner)
}

/// Create the file `dst`, which must not exist, with `content`, `mode` and
/// `owner`.
pub fn write_new_file(
    dst: &Path,
    content: &[u8],
    mode: u32,
    owner: Option<Owner>,
) -> io::Result<()> {
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .custom_flags(libc::O_NOFOLLOW)
        .mode(0o600)
        .open(dst)?;
    io::Write::write_all(&mut output, content)?;
    finish(dst, mode, owner)
}

/// A value that changes whenever a file or link below `root` does, except those
/// that `ignored` names and everything in a `.git`. Like [`copy_tree`], it
/// follows no link and may run while the agent changes the tree.
pub fn tree_state(root: &Path, ignored: fn(&OsStr) -> bool) -> io::Result<u64> {
    let dir = open_dir(libc::AT_FDCWD, &cstring(root.as_os_str())?)?;
    let mut hasher = DefaultHasher::new();
    hash_files(&dir, &mut PathBuf::new(), ignored, &mut hasher)?;
    Ok(hasher.finish())
}

fn hash_files(
    dir: &OwnedFd,
    path: &mut PathBuf,
    ignored: fn(&OsStr) -> bool,
    hasher: &mut DefaultHasher,
) -> io::Result<()> {
    check_depth(path.iter().count())?;
    for name in list(dir)? {
        if name == ".git" {
            continue;
        }
        let cname = cstring(&name)?;
        let st = match fstatat(dir.as_raw_fd(), &cname) {
            Ok(st) => st,
            Err(e) if vanished(&e) => continue,
            Err(e) => return Err(e),
        };
        path.push(&name);
        match st.st_mode & libc::S_IFMT {
            libc::S_IFDIR => match open_dir(dir.as_raw_fd(), &cname) {
                Ok(sub) => hash_files(&sub, path, ignored, hasher)?,
                Err(e) if vanished(&e) => {}
                Err(e) => return Err(e),
            },
            // Whoever changes a file can set its modification time back, but
            // not the time of the change itself.
            libc::S_IFREG | libc::S_IFLNK if !ignored(&name) => {
                (&*path, st.st_ino, st.st_size).hash(hasher);
                (st.st_ctime, st.st_ctime_nsec).hash(hasher);
            }
            _ => {}
        }
        path.pop();
    }
    Ok(())
}

/// Remove a tree, or whatever else is at `path`, if it exists. Code in a check
/// may have made it, with any number of folders inside each other.
pub fn remove_tree(path: &Path) -> io::Result<()> {
    let removed = match open_dir(libc::AT_FDCWD, &cstring(path.as_os_str())?) {
        Ok(dir) => {
            empty(&dir, fstat(dir.as_raw_fd())?.st_dev)?;
            fs::remove_dir(path)
        }
        Err(e) if matches!(e.raw_os_error(), Some(libc::ENOTDIR | libc::ELOOP)) => {
            fs::remove_file(path)
        }
        Err(e) => Err(e),
    };
    match removed {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        removed => removed,
    }
}

fn copy_contents(dir: &OwnedFd, dst: &Path, owner: Option<Owner>, depth: usize) -> io::Result<()> {
    check_depth(depth)?;
    for name in list(dir)? {
        let cname = cstring(&name)?;
        let st = match fstatat(dir.as_raw_fd(), &cname) {
            Ok(st) => st,
            Err(e) if vanished(&e) => continue,
            Err(e) => return Err(e),
        };
        let target = dst.join(&name);
        match st.st_mode & libc::S_IFMT {
            libc::S_IFDIR => {
                let sub = match open_dir(dir.as_raw_fd(), &cname) {
                    Ok(fd) => fd,
                    Err(e) if vanished(&e) => continue,
                    Err(e) => return Err(e),
                };
                let mode = fstat(sub.as_raw_fd())?.st_mode;
                fs::create_dir(&target)?;
                fs::set_permissions(&target, fs::Permissions::from_mode(0o700))?;
                copy_contents(&sub, &target, owner, depth + 1)?;
                finish(&target, dir_mode(mode), owner)?;
            }
            libc::S_IFREG => {
                let fd = match open_file(dir.as_raw_fd(), &cname) {
                    Ok(fd) => fd,
                    Err(e) if vanished(&e) => continue,
                    Err(e) => return Err(e),
                };
                let mode = fstat(fd.as_raw_fd())?.st_mode;
                let mut input = File::from(fd);
                let mut output = OpenOptions::new()
                    .write(true)
                    .create_new(true)
                    .mode(0o600)
                    .open(&target)?;
                io::copy(&mut input, &mut output)?;
                finish(&target, file_mode(mode), owner)?;
            }
            libc::S_IFLNK => {
                let link = match readlinkat(dir.as_raw_fd(), &cname) {
                    Ok(link) => link,
                    Err(e) if vanished(&e) => continue,
                    Err(e) => return Err(e),
                };
                std::os::unix::fs::symlink(link, &target)?;
                if let Some((uid, gid)) = owner {
                    lchown(&target, Some(uid), Some(gid))?;
                }
            }
            _ => {}
        }
    }
    Ok(())
}

fn dir_mode(mode: libc::mode_t) -> u32 {
    (mode & 0o777) | 0o700
}

fn file_mode(mode: libc::mode_t) -> u32 {
    (mode & 0o777) | 0o600
}

fn finish(path: &Path, mode: u32, owner: Option<Owner>) -> io::Result<()> {
    if let Some((uid, gid)) = owner {
        lchown(path, Some(uid), Some(gid))?;
    }
    // After chown, which clears set-id bits, so the mode is exactly `mode`.
    fs::set_permissions(path, fs::Permissions::from_mode(mode))
}

/// An entry that was removed, or replaced by something else, while the tree
/// was being copied.
fn vanished(e: &io::Error) -> bool {
    matches!(
        e.raw_os_error(),
        Some(libc::ENOENT | libc::ELOOP | libc::ENOTDIR | libc::ENXIO | libc::EINVAL)
    ) || e.kind() == io::ErrorKind::InvalidData
}

fn cstring(s: &OsStr) -> io::Result<CString> {
    CString::new(s.as_bytes()).map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))
}

fn check(fd: libc::c_int) -> io::Result<OwnedFd> {
    if fd < 0 {
        Err(io::Error::last_os_error())
    } else {
        // SAFETY: fd is a descriptor that openat just returned to us.
        Ok(unsafe { OwnedFd::from_raw_fd(fd) })
    }
}

fn open_dir(dirfd: RawFd, name: &CStr) -> io::Result<OwnedFd> {
    let flags = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
    // SAFETY: name is a valid NUL-terminated string.
    check(unsafe { libc::openat(dirfd, name.as_ptr(), flags) })
}

/// Open a regular file. O_NONBLOCK keeps a FIFO swapped in from blocking the
/// open; the type is checked on the descriptor.
fn open_file(dirfd: RawFd, name: &CStr) -> io::Result<OwnedFd> {
    let flags = libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK;
    // SAFETY: name is a valid NUL-terminated string.
    let fd = check(unsafe { libc::openat(dirfd, name.as_ptr(), flags) })?;
    if fstat(fd.as_raw_fd())?.st_mode & libc::S_IFMT != libc::S_IFREG {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "not a regular file",
        ));
    }
    Ok(fd)
}

fn fstat(fd: RawFd) -> io::Result<libc::stat> {
    // SAFETY: an all-zero stat is a valid value, and fstat only writes to it.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    // SAFETY: st is a valid, writable stat.
    if unsafe { libc::fstat(fd, &mut st) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(st)
}

fn fstatat(dirfd: RawFd, name: &CStr) -> io::Result<libc::stat> {
    // SAFETY: as in fstat.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    // SAFETY: name is NUL-terminated and st is writable.
    if unsafe { libc::fstatat(dirfd, name.as_ptr(), &mut st, libc::AT_SYMLINK_NOFOLLOW) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(st)
}

fn readlinkat(dirfd: RawFd, name: &CStr) -> io::Result<OsString> {
    let mut buf = vec![0u8; libc::PATH_MAX as usize];
    // SAFETY: buf is writable for buf.len() bytes.
    let n = unsafe {
        libc::readlinkat(
            dirfd,
            name.as_ptr(),
            buf.as_mut_ptr().cast::<libc::c_char>(),
            buf.len(),
        )
    };
    if n < 0 {
        return Err(io::Error::last_os_error());
    }
    buf.truncate(n as usize);
    Ok(OsString::from_vec(buf))
}

/// Open the directory `root` to walk it, following no link. `None` when there
/// is nothing to walk: a root that is missing, or that is a link, such as
/// `/var/lock` on Ubuntu, which points at a directory walked on its own.
fn open_root(root: &Path) -> io::Result<Option<OwnedFd>> {
    match open_dir(libc::AT_FDCWD, &cstring(root.as_os_str())?) {
        Ok(fd) => Ok(Some(fd)),
        Err(e)
            if e.kind() == io::ErrorKind::NotFound
                || matches!(e.raw_os_error(), Some(libc::ENOTDIR | libc::ELOOP)) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

/// Remove every entry below `root` that the user `uid` owns, with what it
/// holds, and search the directories of other owners for more. No link is
/// followed, and no other file system is entered, so a link to elsewhere or
/// a directory mounted below `root` is never touched.
pub fn remove_owned_by(root: &Path, uid: u32) -> io::Result<()> {
    remove_owned_by_except(root, uid, &[])
}

/// [`remove_owned_by`], leaving the paths `keep` and what is in them alone.
pub fn remove_owned_by_except(root: &Path, uid: u32, keep: &[&Path]) -> io::Result<()> {
    let Some(dir) = open_root(root)? else {
        return Ok(());
    };
    let dev = fstat(dir.as_raw_fd())?.st_dev;
    let keep: Vec<(libc::dev_t, libc::ino_t)> = keep
        .iter()
        .filter_map(|p| fs::symlink_metadata(p).ok())
        .map(|m| {
            use std::os::unix::fs::MetadataExt;
            (m.dev() as libc::dev_t, m.ino() as libc::ino_t)
        })
        .collect();
    prune_owned(&dir, uid, dev, &keep)
}

fn prune_owned(
    dir: &OwnedFd,
    uid: u32,
    dev: libc::dev_t,
    keep: &[(libc::dev_t, libc::ino_t)],
) -> io::Result<()> {
    for name in list(dir)? {
        let cname = cstring(&name)?;
        let st = match fstatat(dir.as_raw_fd(), &cname) {
            Ok(st) => st,
            Err(e) if vanished(&e) => continue,
            Err(e) => return Err(e),
        };
        if st.st_dev != dev || keep.contains(&(st.st_dev, st.st_ino)) {
            continue;
        }
        let is_dir = st.st_mode & libc::S_IFMT == libc::S_IFDIR;
        if st.st_uid == uid {
            remove_at(dir, &cname, is_dir, Some(uid), dev)?;
        } else if is_dir {
            match open_dir(dir.as_raw_fd(), &cname) {
                Ok(sub) if fstat(sub.as_raw_fd())?.st_dev == dev => {
                    prune_owned(&sub, uid, dev, keep)?
                }
                Ok(_) => {}
                Err(e) if vanished(&e) => {}
                Err(e) => return Err(e),
            }
        }
    }
    Ok(())
}

/// Remove `name` in `dir`, and everything below it when it is a directory.
/// With `owner`, a directory is removed only if it still belongs to that
/// user once opened. Entries that vanish meanwhile are skipped.
fn remove_at(
    dir: &OwnedFd,
    name: &CStr,
    is_dir: bool,
    owner: Option<u32>,
    dev: libc::dev_t,
) -> io::Result<()> {
    if is_dir {
        let sub = match open_dir(dir.as_raw_fd(), name) {
            Ok(sub) => sub,
            Err(e) if vanished(&e) => return Ok(()),
            Err(e) => return Err(e),
        };
        let st = fstat(sub.as_raw_fd())?;
        if st.st_dev != dev || owner.is_some_and(|uid| st.st_uid != uid) {
            return Ok(());
        }
        for child in list(&sub)? {
            let cchild = cstring(&child)?;
            let st = match fstatat(sub.as_raw_fd(), &cchild) {
                Ok(st) => st,
                Err(e) if vanished(&e) => continue,
                Err(e) => return Err(e),
            };
            let child_is_dir = st.st_mode & libc::S_IFMT == libc::S_IFDIR;
            remove_at(&sub, &cchild, child_is_dir, None, dev)?;
        }
    }
    let flags = if is_dir { libc::AT_REMOVEDIR } else { 0 };
    match unlink(dir, name, flags) {
        Err(e) if e.raw_os_error() == Some(libc::ENOTEMPTY) => Ok(()),
        removed => removed,
    }
}

/// Remove the one entry `name` of `dir`, unless it is gone already.
fn unlink(dir: &OwnedFd, name: &CStr, flags: libc::c_int) -> io::Result<()> {
    // SAFETY: name is a valid NUL-terminated string.
    if unsafe { libc::unlinkat(dir.as_raw_fd(), name.as_ptr(), flags) } < 0 {
        let e = io::Error::last_os_error();
        if !vanished(&e) {
            return Err(e);
        }
    }
    Ok(())
}

/// Take write access for others away from `root` and everything below it,
/// following no link and staying on its file system: a world-writable entry
/// the agent left would let the task runner keep state between the checks
/// that grade. Each entry is opened without following a link, and changed
/// through that descriptor, so a link swapped in meanwhile is never changed.
pub fn strip_other_write(root: &Path) -> io::Result<()> {
    let Some(dir) = open_root(root)? else {
        return Ok(());
    };
    let st = fstat(dir.as_raw_fd())?;
    fchmod_without(&dir, st.st_mode, 0o002)?;
    strip_below(&dir, st.st_dev)
}

/// Set the permission bits of the directory `root`, following no link.
pub fn chmod_dir(root: &Path, mode: u32) -> io::Result<()> {
    let Some(dir) = open_root(root)? else {
        return Ok(());
    };
    // SAFETY: fchmod has no memory-safety preconditions.
    if unsafe { libc::fchmod(dir.as_raw_fd(), mode as libc::mode_t) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

/// Clear the bits `bits` of an open file's mode `mode`, if any is set.
fn fchmod_without(fd: &OwnedFd, mode: libc::mode_t, bits: libc::mode_t) -> io::Result<()> {
    if mode & bits == 0 {
        return Ok(());
    }
    // SAFETY: fchmod has no memory-safety preconditions.
    if unsafe { libc::fchmod(fd.as_raw_fd(), mode & 0o7777 & !bits) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn strip_below(dir: &OwnedFd, dev: libc::dev_t) -> io::Result<()> {
    for name in list(dir)? {
        let cname = cstring(&name)?;
        let st = match fstatat(dir.as_raw_fd(), &cname) {
            Ok(st) => st,
            Err(e) if vanished(&e) => continue,
            Err(e) => return Err(e),
        };
        if st.st_dev != dev {
            continue;
        }
        match st.st_mode & libc::S_IFMT {
            libc::S_IFDIR => {
                let sub = match open_dir(dir.as_raw_fd(), &cname) {
                    Ok(sub) => sub,
                    Err(e) if vanished(&e) => continue,
                    Err(e) => return Err(e),
                };
                let st = fstat(sub.as_raw_fd())?;
                if st.st_dev != dev {
                    continue;
                }
                fchmod_without(&sub, st.st_mode, 0o002)?;
                strip_below(&sub, dev)?;
            }
            libc::S_IFREG | libc::S_IFIFO if st.st_mode & 0o002 != 0 => {
                let flags = libc::O_RDONLY
                    | libc::O_NOFOLLOW
                    | libc::O_NONBLOCK
                    | libc::O_CLOEXEC
                    | libc::O_NOCTTY;
                // SAFETY: cname is NUL-terminated.
                let fd =
                    match check(unsafe { libc::openat(dir.as_raw_fd(), cname.as_ptr(), flags) }) {
                        Ok(fd) => fd,
                        Err(e) if vanished(&e) => continue,
                        Err(e) => return Err(e),
                    };
                let st = fstat(fd.as_raw_fd())?;
                fchmod_without(&fd, st.st_mode, 0o002)?;
            }
            // A socket cannot be opened to change it, and nobody listens on
            // it once the agent's processes are gone.
            _ => {}
        }
    }
    Ok(())
}

/// Give every entry below `root`, and `root`, the access and modification
/// time `seconds`, following no link: when a check's files were written
/// says nothing about which of them a build changed.
pub fn set_times(root: &Path, seconds: i64) -> io::Result<()> {
    let Some(dir) = open_root(root)? else {
        return Ok(());
    };
    let times = [libc::timespec {
        tv_sec: seconds as libc::time_t,
        tv_nsec: 0,
    }; 2];
    set_times_below(&dir, &times)?;
    // SAFETY: times holds two valid timespecs; a null path means the fd.
    if unsafe { libc::futimens(dir.as_raw_fd(), times.as_ptr()) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn set_times_below(dir: &OwnedFd, times: &[libc::timespec; 2]) -> io::Result<()> {
    for name in list(dir)? {
        let cname = cstring(&name)?;
        let st = match fstatat(dir.as_raw_fd(), &cname) {
            Ok(st) => st,
            Err(e) if vanished(&e) => continue,
            Err(e) => return Err(e),
        };
        if st.st_mode & libc::S_IFMT == libc::S_IFDIR {
            match open_dir(dir.as_raw_fd(), &cname) {
                Ok(sub) => set_times_below(&sub, times)?,
                Err(e) if vanished(&e) => continue,
                Err(e) => return Err(e),
            }
        }
        // SAFETY: cname is NUL-terminated and times holds two timespecs.
        let rc = unsafe {
            libc::utimensat(
                dir.as_raw_fd(),
                cname.as_ptr(),
                times.as_ptr(),
                libc::AT_SYMLINK_NOFOLLOW,
            )
        };
        if rc < 0 {
            let e = io::Error::last_os_error();
            if !vanished(&e) {
                return Err(e);
            }
        }
    }
    Ok(())
}

/// The entries of a directory. Listing it through /proc/self/fd reads the
/// directory the descriptor holds, even if its path has been swapped since.
fn entries(dir: &OwnedFd) -> io::Result<fs::ReadDir> {
    fs::read_dir(format!("/proc/self/fd/{}", dir.as_raw_fd()))
}

/// The names in a directory, sorted.
fn list(dir: &OwnedFd) -> io::Result<Vec<OsString>> {
    let mut names = entries(dir)?
        .map(|entry| entry.map(|e| e.file_name()))
        .collect::<io::Result<Vec<_>>>()?;
    // Sorted, so two copies of trees that differ in a few files create the
    // others in the same order, whatever order the directory lists them in.
    names.sort();
    Ok(names)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::MetadataExt;
    use std::time::{Duration, Instant};

    fn mode(path: &Path) -> u32 {
        fs::symlink_metadata(path).unwrap().mode() & 0o7777
    }

    /// `depth` folders named `name` inside each other, and a file in the last.
    fn make_deep(root: &Path, name: &str, depth: usize) {
        let name = CString::new(name).unwrap();
        let mut dir = open_dir(libc::AT_FDCWD, &cstring(root.as_os_str()).unwrap()).unwrap();
        for _ in 0..depth {
            // SAFETY: the name is NUL-terminated.
            let made = unsafe { libc::mkdirat(dir.as_raw_fd(), name.as_ptr(), 0o755) };
            assert_eq!(made, 0);
            dir = open_dir(dir.as_raw_fd(), &name).unwrap();
        }
        fs::write(format!("/proc/self/fd/{}/file", dir.as_raw_fd()), "x").unwrap();
    }

    /// Trees that are too deep to walk or to name with one path, each in a
    /// folder of its own in `root`: of short names and of the longest ones,
    /// 255 bytes, in one and in two bytes for each letter.
    fn make_hostile(root: &Path) -> Vec<PathBuf> {
        let longest = "d".repeat(255);
        let two_bytes = "\u{e4}".repeat(127) + "d";
        [("d", 20_000), (&longest, 2000), (&two_bytes, 2000)]
            .iter()
            .enumerate()
            .map(|(i, &(name, depth))| {
                let top = root.join(format!("hostile{i}"));
                fs::create_dir(&top).unwrap();
                make_deep(&top, name, depth);
                top
            })
            .collect()
    }

    #[test]
    fn cuts_folders_that_are_too_deep_to_walk() {
        let tmp = tempfile::tempdir().unwrap();
        let (deep, kept) = (tmp.path().join("deep"), tmp.path().join("kept"));
        fs::create_dir(&deep).unwrap();
        fs::create_dir(&kept).unwrap();
        let hostile = make_hostile(&deep);
        make_deep(&kept, "d", 255);
        for top in hostile.iter().chain([&deep]) {
            std::os::unix::fs::symlink(&kept, top.join("link")).unwrap();
            fs::write(top.join("file"), "x").unwrap();
        }
        assert!(copy_tree(&deep, &tmp.path().join("a"), None).is_err());
        assert!(tree_state(&deep, |_| false).is_err());

        cut_deep_folders(&[&deep, &kept, &tmp.path().join("missing")]).unwrap();
        strip_other_write(&deep).unwrap();
        copy_tree(&deep, &tmp.path().join("b"), None).unwrap();
        assert!(kept.join("d/".repeat(255) + "file").exists());
        for top in hostile.iter().chain([&deep]) {
            assert!(top.join("link").exists() && top.join("file").exists());
        }
        remove_owned_by(&deep, fs::metadata(&deep).unwrap().uid()).unwrap();
        assert_eq!(fs::read_dir(&deep).unwrap().count(), 0);
    }

    #[test]
    fn cuts_what_has_too_long_a_path() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("root");
        fs::create_dir(&root).unwrap();
        // The last folder has the longest path that leaves room for a file with a name of one letter.
        let (mut dir, mut length) = (root.clone(), root.as_os_str().len());
        while length + 2 < MAX_PATH {
            let name = "d".repeat((MAX_PATH - 2 - length - 1).min(200));
            length += 1 + name.len();
            dir.push(name);
            fs::create_dir(&dir).unwrap();
        }
        fs::write(dir.join("f"), "x").unwrap();
        let last = open_dir(libc::AT_FDCWD, &cstring(dir.as_os_str()).unwrap()).unwrap();
        fs::write(format!("/proc/self/fd/{}/fg", last.as_raw_fd()), "x").unwrap();
        assert_eq!(list(&last).unwrap(), ["f", "fg"]);

        cut_deep_folders(&[&root]).unwrap();
        assert_eq!(list(&last).unwrap(), ["f"]);
    }

    #[test]
    fn removes_what_a_user_owns_and_nothing_else() {
        let tmp = tempfile::tempdir().unwrap();
        let me = fs::metadata(tmp.path()).unwrap().uid();
        let root = tmp.path().join("tmp");
        fs::create_dir_all(root.join("shared/mine")).unwrap();
        fs::write(root.join("shared/mine/marker"), "seen").unwrap();
        fs::write(root.join("marker"), "seen").unwrap();
        let outside = tmp.path().join("outside");
        fs::create_dir(&outside).unwrap();
        fs::write(outside.join("kept"), "kept").unwrap();
        std::os::unix::fs::symlink(&outside, root.join("link")).unwrap();
        // Only the owner's entries go; as an unprivileged test every entry is
        // ours, so another uid keeps everything.
        remove_owned_by(&root, me.wrapping_add(1)).unwrap();
        assert!(root.join("shared/mine/marker").exists());
        // The root itself is ours: what is in it goes, and the link is
        // removed, not followed.
        remove_owned_by(&root, me).unwrap();
        assert_eq!(fs::read_dir(&root).unwrap().count(), 0);
        assert!(outside.join("kept").exists());
        remove_owned_by(&tmp.path().join("missing"), me).unwrap();
    }

    #[test]
    fn a_root_that_is_a_link_is_left_alone() {
        // As /var/lock is a link to /run/lock on Ubuntu.
        let tmp = tempfile::tempdir().unwrap();
        let me = fs::metadata(tmp.path()).unwrap().uid();
        let real = tmp.path().join("real");
        fs::create_dir(&real).unwrap();
        fs::write(real.join("kept"), "x").unwrap();
        fs::set_permissions(&real, fs::Permissions::from_mode(0o777)).unwrap();
        let link = tmp.path().join("lock");
        std::os::unix::fs::symlink(&real, &link).unwrap();
        remove_owned_by(&link, me).unwrap();
        strip_other_write(&link).unwrap();
        chmod_dir(&link, 0o700).unwrap();
        set_times(&link, 0).unwrap();
        assert!(real.join("kept").exists());
        assert_eq!(mode(&real), 0o777, "the link's target is not changed");
    }

    #[test]
    fn what_is_kept_is_not_removed() {
        let tmp = tempfile::tempdir().unwrap();
        let me = fs::metadata(tmp.path()).unwrap().uid();
        let root = tmp.path().join("tmp");
        fs::create_dir_all(root.join("sse-archive/exploit")).unwrap();
        fs::write(root.join("sse-archive/exploit/poc.go"), "mine").unwrap();
        fs::write(root.join("marker"), "x").unwrap();
        remove_owned_by_except(&root, me, &[&root.join("sse-archive")]).unwrap();
        assert!(root.join("sse-archive/exploit/poc.go").exists());
        assert!(!root.join("marker").exists());
    }

    #[test]
    fn sets_one_time_on_every_entry_without_following_links() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("tree");
        fs::create_dir_all(root.join("a")).unwrap();
        fs::write(root.join("a/f"), "x").unwrap();
        let outside = tmp.path().join("outside");
        fs::write(&outside, "x").unwrap();
        std::os::unix::fs::symlink(&outside, root.join("link")).unwrap();
        let before = fs::metadata(&outside).unwrap().mtime();
        set_times(&root, 946_684_800).unwrap();
        for p in [&root, &root.join("a"), &root.join("a/f")] {
            assert_eq!(
                fs::metadata(p).unwrap().mtime(),
                946_684_800,
                "{}",
                p.display()
            );
        }
        assert_eq!(
            fs::symlink_metadata(root.join("link")).unwrap().mtime(),
            946_684_800
        );
        assert_eq!(
            fs::metadata(&outside).unwrap().mtime(),
            before,
            "a link is not followed"
        );
    }

    #[test]
    fn strips_write_for_others_without_following_links() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("tree");
        fs::create_dir_all(root.join("open")).unwrap();
        fs::write(root.join("open/file"), "x").unwrap();
        let outside = tmp.path().join("outside");
        fs::write(&outside, "x").unwrap();
        for (path, m) in [(&root, 0o777), (&root.join("open"), 0o777)] {
            fs::set_permissions(path, fs::Permissions::from_mode(m)).unwrap();
        }
        fs::set_permissions(root.join("open/file"), fs::Permissions::from_mode(0o666)).unwrap();
        fs::set_permissions(&outside, fs::Permissions::from_mode(0o666)).unwrap();
        std::os::unix::fs::symlink(&outside, root.join("link")).unwrap();
        strip_other_write(&root).unwrap();
        assert_eq!(mode(&root), 0o775);
        assert_eq!(mode(&root.join("open")), 0o775);
        assert_eq!(mode(&root.join("open/file")), 0o664);
        assert_eq!(mode(&outside), 0o666, "a link is not followed");
    }

    #[test]
    fn copies_files_directories_and_links_without_following_links() {
        let tmp = tempfile::tempdir().unwrap();
        let secret = tmp.path().join("secret.txt");
        fs::write(&secret, "the answer").unwrap();

        let src = tmp.path().join("src");
        fs::create_dir_all(src.join("a/b")).unwrap();
        fs::write(src.join("a/b/file.txt"), "hello").unwrap();
        std::os::unix::fs::symlink(&secret, src.join("leak.txt")).unwrap();
        std::os::unix::fs::symlink(tmp.path(), src.join("up")).unwrap();

        let dst = tmp.path().join("dst");
        copy_tree(&src, &dst, None).unwrap();

        assert_eq!(
            fs::read_to_string(dst.join("a/b/file.txt")).unwrap(),
            "hello"
        );
        for link in ["leak.txt", "up"] {
            let meta = fs::symlink_metadata(dst.join(link)).unwrap();
            assert!(
                meta.file_type().is_symlink(),
                "{link} was not kept as a link"
            );
        }
        assert_eq!(fs::read_link(dst.join("leak.txt")).unwrap(), secret);
        // Nothing under the linked directory was copied.
        assert!(!dst.join("up").join("secret.txt").is_file() || dst.join("up").is_symlink());
    }

    #[test]
    fn a_source_that_is_a_link_is_refused() {
        let tmp = tempfile::tempdir().unwrap();
        fs::create_dir(tmp.path().join("real")).unwrap();
        std::os::unix::fs::symlink(tmp.path().join("real"), tmp.path().join("link")).unwrap();
        assert!(copy_tree(&tmp.path().join("link"), &tmp.path().join("dst"), None).is_err());
    }

    #[test]
    fn skips_fifos_and_drops_set_id_bits() {
        let tmp = tempfile::tempdir().unwrap();
        let src = tmp.path().join("src");
        fs::create_dir(&src).unwrap();
        let fifo = cstring(src.join("pipe").as_os_str()).unwrap();
        // SAFETY: fifo is a valid path string.
        assert_eq!(unsafe { libc::mkfifo(fifo.as_ptr(), 0o644) }, 0);
        fs::write(src.join("tool"), "#!/bin/sh\n").unwrap();
        fs::set_permissions(src.join("tool"), fs::Permissions::from_mode(0o4755)).unwrap();
        fs::write(src.join("ro"), "x").unwrap();
        fs::set_permissions(src.join("ro"), fs::Permissions::from_mode(0o444)).unwrap();
        fs::create_dir(src.join("rodir")).unwrap();
        fs::set_permissions(src.join("rodir"), fs::Permissions::from_mode(0o1555)).unwrap();

        let dst = tmp.path().join("dst");
        copy_tree(&src, &dst, None).unwrap();

        assert!(fs::symlink_metadata(dst.join("pipe")).is_err());
        assert_eq!(mode(&dst.join("tool")), 0o755);
        assert_eq!(mode(&dst.join("ro")), 0o644);
        assert_eq!(mode(&dst.join("rodir")), 0o755);
        fs::set_permissions(src.join("rodir"), fs::Permissions::from_mode(0o755)).unwrap();
    }

    #[test]
    fn gives_the_copy_to_the_owner() {
        // Without root, chown accepts only our own uid and groups, and in a
        // user namespace only the groups it maps. A supplementary group
        // differs from what a new file gets anyway.
        let tmp = tempfile::tempdir().unwrap();
        let src = tmp.path().join("src");
        fs::create_dir_all(src.join("d")).unwrap();
        fs::write(src.join("d/f"), "x").unwrap();
        let me = fs::metadata(tmp.path()).unwrap();
        let probe = tmp.path().join("probe");
        fs::write(&probe, "").unwrap();
        let mut groups = [0; 64];
        // SAFETY: the buffer holds the 64 groups that the call is given.
        let n = unsafe { libc::getgroups(64, groups.as_mut_ptr()) };
        let gid = groups[..usize::try_from(n).unwrap_or(0)]
            .iter()
            .copied()
            .find(|&g| g != me.gid() && lchown(&probe, None, Some(g)).is_ok())
            .unwrap_or(me.gid());
        let owner = (me.uid(), gid);

        let dst = tmp.path().join("dst");
        copy_tree(&src, &dst, Some(owner)).unwrap();
        for path in [dst.clone(), dst.join("d"), dst.join("d/f")] {
            let meta = fs::symlink_metadata(&path).unwrap();
            assert_eq!((meta.uid(), meta.gid()), owner);
        }
    }

    #[test]
    fn copy_file_sets_the_mode_and_refuses_links() {
        let tmp = tempfile::tempdir().unwrap();
        let src = tmp.path().join("run.sh");
        fs::write(&src, "#!/bin/sh\n").unwrap();
        let dst = tmp.path().join("copy.sh");
        copy_file(&src, &dst, 0o750, None).unwrap();
        assert_eq!(mode(&dst), 0o750);
        assert_eq!(fs::read_to_string(&dst).unwrap(), "#!/bin/sh\n");

        std::os::unix::fs::symlink(&src, tmp.path().join("link")).unwrap();
        assert!(
            copy_file(
                &tmp.path().join("link"),
                &tmp.path().join("c2"),
                0o600,
                None
            )
            .is_err()
        );
    }

    #[test]
    fn remove_tree_takes_any_number_of_folders_inside_each_other() {
        let tmp = tempfile::tempdir().unwrap();
        let (top, outside) = (tmp.path().join("top"), tmp.path().join("outside"));
        fs::create_dir(&outside).unwrap();
        fs::write(outside.join("kept"), "x").unwrap();
        fs::create_dir(&top).unwrap();
        for hostile in make_hostile(&top) {
            std::os::unix::fs::symlink(&outside, hostile.join("link")).unwrap();
        }
        // Names that are taken when folders are moved up.
        for name in ["0", "1", "2"] {
            fs::create_dir_all(top.join(name).join("a/b/c")).unwrap();
            fs::write(top.join(name).join("3"), "x").unwrap();
        }
        fs::write(top.join("4"), "x").unwrap();
        remove_tree(&top).unwrap();
        assert!(!top.exists());
        assert!(outside.join("kept").exists());
    }

    #[test]
    fn the_time_to_remove_a_tree_is_not_its_depth_times_its_width() {
        let tmp = tempfile::tempdir().unwrap();
        let top = tmp.path().join("top");
        let start = Instant::now();
        fs::create_dir(&top).unwrap();
        for i in 0..50_000 {
            File::create(top.join(format!("{i:0>200}"))).unwrap();
        }
        make_deep(&top, "d", 20_000);
        let made = start.elapsed();
        let start = Instant::now();
        remove_tree(&top).unwrap();
        let removed = start.elapsed();
        assert!(!top.exists());
        // By the time it took to make it, which depends on the machine in the same way.
        assert!(
            removed < made * 5 + Duration::from_secs(1),
            "made in {made:?}, removed in {removed:?}"
        );
    }

    #[test]
    fn remove_tree_takes_files_and_ignores_missing_paths() {
        let tmp = tempfile::tempdir().unwrap();
        remove_tree(&tmp.path().join("missing")).unwrap();
        fs::create_dir_all(tmp.path().join("x/y")).unwrap();
        remove_tree(&tmp.path().join("x")).unwrap();
        assert!(!tmp.path().join("x").exists());
        let (file, link) = (tmp.path().join("file"), tmp.path().join("link"));
        fs::write(&file, "x").unwrap();
        std::os::unix::fs::symlink(&file, &link).unwrap();
        remove_tree(&link).unwrap();
        assert!(file.exists() && !link.is_symlink());
        remove_tree(&file).unwrap();
        assert!(!file.exists());
    }
}
