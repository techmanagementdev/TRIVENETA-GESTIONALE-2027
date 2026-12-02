"use client"

import React, { useRef, useState } from 'react'
import { CameraIcon, ArrowUpTrayIcon } from '@heroicons/react/24/outline'

interface PhotoUploadProps {
	onPhotoSelect: (files: File | File[]) => void
	disabled?: boolean
}

export default function PhotoUpload({ onPhotoSelect, disabled = false }: PhotoUploadProps) {
	const fileInputRef = useRef<HTMLInputElement>(null)
	const videoRef = useRef<HTMLVideoElement>(null)
	const [livePhotoModal, setLivePhotoModal] = useState(false)
	const [stream, setStream] = useState<MediaStream | null>(null)
	const [startingCamera, setStartingCamera] = useState(false)

	const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
		const files = e.target.files
		if (files && files.length > 0) {
			const filesArray = Array.from(files)
			onPhotoSelect(filesArray.length === 1 ? filesArray[0] : filesArray)
			e.target.value = ''
		}
	}

	const openFilePicker = () => {
		if (disabled) return
		fileInputRef.current?.click()
	}

	const handleStartCamera = async () => {
		if (disabled || startingCamera) return
		setStartingCamera(true)
		try {
			const mediaStream = await navigator.mediaDevices.getUserMedia({
				video: { facingMode: { ideal: 'environment' } }
			})
			setStream(mediaStream)
			setLivePhotoModal(true)
			setTimeout(() => {
				if (videoRef.current) {
					videoRef.current.srcObject = mediaStream
				}
			}, 50)
		} catch (err) {
			// Fallback alert for denied/unavailable camera
			alert('Impossibile accedere alla fotocamera.')
		} finally {
			setStartingCamera(false)
		}
	}

	const stopStream = () => {
		if (videoRef.current && videoRef.current.srcObject) {
			;(videoRef.current.srcObject as MediaStream).getTracks().forEach(t => t.stop())
			videoRef.current.srcObject = null
		}
		setStream(null)
	}

	const handleCapturePhoto = async () => {
		if (!videoRef.current) return
		const video = videoRef.current
		const canvas = document.createElement('canvas')
		canvas.width = video.videoWidth
		canvas.height = video.videoHeight
		const ctx = canvas.getContext('2d')
		if (ctx) {
			ctx.drawImage(video, 0, 0, canvas.width, canvas.height)
			canvas.toBlob(
				async blob => {
					if (blob) {
						const file = new File([blob], `LivePhoto_${Date.now()}.jpg`, { type: 'image/jpeg' })
						onPhotoSelect(file)
					}
				},
				'image/jpeg',
				0.85
			)
		}
		stopStream()
		setLivePhotoModal(false)
	}

	const handleCloseModal = () => {
		stopStream()
		setLivePhotoModal(false)
	}

	return (
		<div className="flex flex-col items-center justify-center w-full">
			<input
				ref={fileInputRef}
				type="file"
				accept="image/*,.heic,.heif"
				multiple
				onChange={handleFileChange}
				className="hidden"
				disabled={disabled}
			/>
			<div className="w-full flex gap-4">
				{/* Live Capture */}
				<div
					role="button"
					tabIndex={0}
					onClick={handleStartCamera}
					onKeyDown={e => {
						if (e.key === 'Enter' || e.key === ' ') handleStartCamera()
					}}
					className="flex-1 h-32 md:h-40 border border-dashed border-[#007AFF] bg-[#007AFF0D] rounded-2xl flex flex-col items-center justify-center cursor-pointer hover:bg-[#007AFF1A] p-3 md:p-4 disabled:opacity-50"
					aria-disabled={disabled || startingCamera}
				>
					<CameraIcon className="w-7 h-7 md:w-10 md:h-10 text-[#007BFF] mb-2" />
					<span className="text-[#007BFF] font-medium text-sm">Live Capture</span>
				</div>

				{/* Upload Photo */}
				<div
					role="button"
					tabIndex={0}
					onClick={openFilePicker}
					onKeyDown={e => {
						if (e.key === 'Enter' || e.key === ' ') openFilePicker()
					}}
					className="flex-1 h-32 md:h-40 border border-dashed border-[#007AFF] bg-[#007AFF0D] rounded-2xl flex flex-col items-center justify-center cursor-pointer hover:bg-[#007AFF1A] p-3 md:p-4 disabled:opacity-50"
					aria-disabled={disabled}
				>
					<ArrowUpTrayIcon className="w-7 h-7 md:w-10 md:h-10 text-[#007BFF] mb-2" />
					<span className="text-[#007BFF] font-medium text-sm">Upload Photo</span>
				</div>
			</div>

			{livePhotoModal && (
				<div className="fixed inset-0 z-[100] flex flex-col bg-black w-screen h-screen">
					<video
						ref={videoRef}
						autoPlay
						playsInline
						className="absolute inset-0 w-full h-full object-cover"
						style={{ objectFit: 'cover', width: '100vw', height: '100vh' }}
					/>
					<div
						className="absolute bottom-0 left-0 right-0 bg-gradient-to-t from-black/80 via-black/60 to-transparent p-4 flex flex-col gap-3"
						style={{ paddingBottom: 'max(1rem, env(safe-area-inset-bottom))' }}
					>
						<div className="flex gap-3 justify-center max-w-2xl mx-auto w-full">
							<button
								onClick={handleCapturePhoto}
								className="flex-1 text-base md:text-lg py-4 md:py-6 font-semibold bg-primary-500 hover:bg-primary-600 text-white rounded-lg transition-colors"
							>
								Capture Photo
							</button>
							<button
								onClick={handleCloseModal}
								className="flex-1 text-base md:text-lg py-4 md:py-6 font-semibold bg-white/10 border border-white/20 text-white hover:bg-white/20 rounded-lg transition-colors"
							>
								Cancel
							</button>
						</div>
					</div>
				</div>
			)}
		</div>
	)
}

